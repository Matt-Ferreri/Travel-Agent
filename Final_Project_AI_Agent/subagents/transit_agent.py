"""Transit / logistics subagent — validates public-transit reachability via plan_transit_route."""
from __future__ import annotations

from typing import Any

from permissions.policy import check_tool
from tools.registry import _haversine_m, _resolve_city_coords, execute_tool

# Flag long trips for no-car itineraries (seconds).
_LONG_TRIP_SEC = 90 * 60
_MAX_DESTINATIONS_HARD = 8


def _day_key(dest: dict[str, Any]) -> Any:
    """Group key for a destination; default day 1 when unset."""
    for field in ("day", "date", "day_index"):
        value = dest.get(field)
        if value is None or value == "":
            continue
        return value
    return 1


def _day_sort_key(key: Any) -> tuple:
    """Stable sort: numeric days first, then strings."""
    if isinstance(key, int):
        return (0, key, "")
    if isinstance(key, float):
        return (0, int(key), "")
    text = str(key)
    if text.isdigit():
        return (0, int(text), "")
    return (1, 0, text)


def _order_by_proximity(
    origin_lat: float,
    origin_lon: float,
    destinations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Nearest-neighbor order starting from origin (greedy itinerary walk)."""
    remaining = list(destinations)
    ordered: list[dict[str, Any]] = []
    cur_lat, cur_lon = origin_lat, origin_lon
    while remaining:
        best_i = 0
        best_dist = float("inf")
        for i, dest in enumerate(remaining):
            try:
                d_lat = float(dest["lat"])
                d_lon = float(dest["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            dist = _haversine_m(cur_lat, cur_lon, d_lat, d_lon)
            if dist < best_dist:
                best_dist = dist
                best_i = i
        next_dest = remaining.pop(best_i)
        ordered.append(next_dest)
        try:
            cur_lat = float(next_dest["lat"])
            cur_lon = float(next_dest["lon"])
        except (KeyError, TypeError, ValueError):
            pass
    return ordered


def _group_and_order_by_day(
    destinations: list[dict[str, Any]],
    origin_lat: float,
    origin_lon: float,
    cap: int,
) -> list[tuple[Any, list[dict[str, Any]]]]:
    """
    Group by day, nearest-neighbor order within each day from city center,
    then apply a global destination cap in day order.
    """
    groups: dict[Any, list[dict[str, Any]]] = {}
    for dest in destinations:
        groups.setdefault(_day_key(dest), []).append(dest)

    ordered_days: list[tuple[Any, list[dict[str, Any]]]] = []
    remaining_cap = cap
    for key in sorted(groups.keys(), key=_day_sort_key):
        if remaining_cap <= 0:
            break
        day_ordered = _order_by_proximity(origin_lat, origin_lon, groups[key])
        slice_dests = day_ordered[:remaining_cap]
        if slice_dests:
            ordered_days.append((key, slice_dests))
            remaining_cap -= len(slice_dests)
    return ordered_days


def run_transit_subagent(
    city: str,
    destinations: list[dict[str, Any]] | None = None,
    interests: list[str] | None = None,
    transit_friendly_only: bool = False,
    max_destinations: int = 5,
    from_lat: float | None = None,
    from_lon: float | None = None,
    depart_time: str | None = None,
    max_transfers: int | None = None,
) -> dict[str, Any]:
    """
    Validate transit along a day itinerary.

    Within each day, destinations are reordered by proximity (nearest-neighbor
    from city center), then routed as center → A → B → C. Each new day resets
    the origin to city center (or from_lat/from_lon override). Optional
    destination fields: day / date / day_index.
    """
    city = (city or "").strip()
    if not city:
        return {
            "subagent": "transit",
            "status": "error",
            "error": "city is required",
            "steps": [],
            "routes": [],
            "conflicts": [],
        }

    cap = max(1, min(_MAX_DESTINATIONS_HARD, int(max_destinations or 5)))
    steps: list[dict[str, Any]] = []
    dest_list = [d for d in (destinations or []) if isinstance(d, dict)]

    if not dest_list:
        lookup_args: dict[str, Any] = {
            "city": city,
            "interests": [str(i).strip() for i in (interests or []) if str(i).strip()],
            "transit_friendly_only": bool(transit_friendly_only),
            "include_synthetic": False,
        }
        decision = check_tool("lookup_places")
        lookup_step: dict[str, Any] = {
            "tool": "lookup_places",
            "permission": decision.status,
            "input": {k: v for k, v in lookup_args.items() if v not in (None, [], "")},
        }
        if decision.status != "allowed":
            lookup_step["status"] = decision.status
            lookup_step["error"] = decision.reason
            return {
                "subagent": "transit",
                "status": decision.status,
                "city": city,
                "error": decision.reason,
                "steps": [lookup_step],
                "routes": [],
                "conflicts": [],
                "notes": "Transit subagent blocked looking up places.",
            }
        try:
            places_result = execute_tool("lookup_places", lookup_args)
            lookup_step["status"] = "ok"
            lookup_step["result_summary"] = {
                "count": places_result.get("count"),
                "mode": places_result.get("mode"),
            }
            steps.append(lookup_step)
            for place in list(places_result.get("places") or []):
                if not isinstance(place, dict):
                    continue
                if place.get("lat") is None or place.get("lon") is None:
                    continue
                dest_list.append(
                    {
                        "name": place.get("name"),
                        "lat": place.get("lat"),
                        "lon": place.get("lon"),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            lookup_step["status"] = "error"
            lookup_step["error"] = str(exc)
            steps.append(lookup_step)
            return {
                "subagent": "transit",
                "status": "error",
                "city": city,
                "error": str(exc),
                "steps": steps,
                "routes": [],
                "conflicts": [],
            }

    try:
        if from_lat is not None and from_lon is not None:
            origin_lat, origin_lon = float(from_lat), float(from_lon)
            origin_meta = {"source": "caller"}
        else:
            origin_lat, origin_lon, origin_meta = _resolve_city_coords(city)
    except Exception as exc:  # noqa: BLE001
        return {
            "subagent": "transit",
            "status": "error",
            "city": city,
            "error": f"Could not resolve origin: {exc}",
            "steps": steps,
            "routes": [],
            "conflicts": [],
        }

    day_plans = _group_and_order_by_day(dest_list, origin_lat, origin_lon, cap)
    origin_label = f"{city} center"

    tool_name = "plan_transit_route"
    decision = check_tool(tool_name)
    if decision.status != "allowed":
        return {
            "subagent": "transit",
            "status": decision.status,
            "city": city,
            "error": decision.reason,
            "steps": steps
            + [
                {
                    "tool": tool_name,
                    "permission": decision.status,
                    "status": decision.status,
                    "error": decision.reason,
                }
            ],
            "routes": [],
            "conflicts": [],
            "notes": "Transit subagent blocked by permission policy.",
        }

    routes: list[dict[str, Any]] = []
    conflicts: list[str] = []
    for day_key, day_dests in day_plans:
        prev_lat, prev_lon = origin_lat, origin_lon
        prev_label = origin_label
        for dest in day_dests:
            try:
                d_lat = float(dest["lat"])
                d_lon = float(dest["lon"])
            except (KeyError, TypeError, ValueError):
                conflicts.append(
                    f"Skipped destination with invalid coords: {dest.get('name') or dest}"
                )
                continue

            name = str(dest.get("name") or f"{d_lat:.4f},{d_lon:.4f}")
            args: dict[str, Any] = {
                "from_lat": prev_lat,
                "from_lon": prev_lon,
                "to_lat": d_lat,
                "to_lon": d_lon,
                "destination_name": name,
            }
            if depart_time:
                args["depart_time"] = str(depart_time)
            if max_transfers is not None:
                args["max_transfers"] = int(max_transfers)

            step: dict[str, Any] = {
                "tool": tool_name,
                "permission": "allowed",
                "input": {
                    "day": day_key,
                    "from": prev_label,
                    "destination_name": name,
                    "to_lat": d_lat,
                    "to_lon": d_lon,
                },
            }
            try:
                result = execute_tool(tool_name, args)
                step["status"] = "ok"
                step["result_summary"] = {
                    "reachable": result.get("reachable"),
                    "duration_sec": result.get("duration_sec"),
                    "transfers": result.get("transfers"),
                    "mode": result.get("mode"),
                }
                routes.append(
                    {
                        "day": day_key,
                        "from": prev_label,
                        "from_lat": prev_lat,
                        "from_lon": prev_lon,
                        "destination": name,
                        "lat": d_lat,
                        "lon": d_lon,
                        "reachable": bool(result.get("reachable")),
                        "walk_only": bool(result.get("walk_only")),
                        "duration_sec": result.get("duration_sec"),
                        "transfers": result.get("transfers"),
                        "legs": (result.get("legs") or [])[:6],
                        "mode": result.get("mode"),
                        "is_fixture": result.get("is_fixture"),
                        "note": result.get("note"),
                        "attribution": result.get("attribution"),
                    }
                )
                if not result.get("reachable"):
                    conflicts.append(
                        f"{name} is not practically reachable by public transit from {prev_label} "
                        f"(see transit notes)."
                    )
                else:
                    dur = result.get("duration_sec")
                    if isinstance(dur, int) and dur > _LONG_TRIP_SEC:
                        conflicts.append(
                            f"{name} transit time is ~{dur // 60} min from {prev_label} — "
                            "consider a closer cluster for no-car days."
                        )
                    if result.get("walk_only"):
                        conflicts.append(
                            f"{name} returned walk-only routing from {prev_label}; "
                            "confirm distance is acceptable without a car."
                        )
            except Exception as exc:  # noqa: BLE001
                step["status"] = "error"
                step["error"] = str(exc)
                conflicts.append(f"Transit plan failed for {name}: {exc}")
            steps.append(step)

            # Next leg starts from this destination even if routing failed.
            prev_lat, prev_lon = d_lat, d_lon
            prev_label = name

    reachable_n = sum(1 for r in routes if r.get("reachable"))
    day_count = len(day_plans)
    notes = [
        f"Transit subagent validated {len(routes)} stop(s) across {day_count} day(s) "
        f"({reachable_n} reachable), chaining previous stop → next "
        f"(each day starts from {origin_label}; stops ordered by proximity).",
        "Keep request volume low — only validate selected itinerary stops.",
    ]
    if routes:
        attr = next((r.get("attribution") for r in routes if r.get("attribution")), None)
        if attr:
            notes.append(str(attr))

    return {
        "subagent": "transit",
        "status": "ok",
        "city": city,
        "tool_used": tool_name,
        "origin": {
            "lat": origin_lat,
            "lon": origin_lon,
            "label": origin_label,
            "meta": origin_meta,
        },
        "day_count": day_count,
        "count": len(routes),
        "reachable_count": reachable_n,
        "routes": routes,
        "steps": steps,
        "notes": " ".join(notes),
        "conflicts": conflicts,
        "attribution": (
            "Transit routing via Transitous (https://transitous.org/); "
            "data sources: https://transitous.org/sources/; © OpenStreetMap contributors"
        ),
    }
