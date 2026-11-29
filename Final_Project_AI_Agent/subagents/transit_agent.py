"""Transit / logistics subagent — validates public-transit reachability via plan_transit_route."""
from __future__ import annotations

from typing import Any

from permissions.policy import check_tool
from tools.registry import _resolve_city_coords, execute_tool

# Flag long trips for no-car itineraries (seconds).
_LONG_TRIP_SEC = 90 * 60
_MAX_DESTINATIONS_HARD = 8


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
    """Validate transit from city center (or override) to destinations."""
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

    dest_list = dest_list[:cap]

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
    for dest in dest_list:
        try:
            d_lat = float(dest["lat"])
            d_lon = float(dest["lon"])
        except (KeyError, TypeError, ValueError):
            conflicts.append(f"Skipped destination with invalid coords: {dest.get('name') or dest}")
            continue

        name = str(dest.get("name") or f"{d_lat:.4f},{d_lon:.4f}")
        args: dict[str, Any] = {
            "from_lat": origin_lat,
            "from_lon": origin_lon,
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
            "input": {"destination_name": name, "to_lat": d_lat, "to_lon": d_lon},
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
                    f"{name} is not practically reachable by public transit from {city} center "
                    f"(see transit notes)."
                )
            else:
                dur = result.get("duration_sec")
                if isinstance(dur, int) and dur > _LONG_TRIP_SEC:
                    conflicts.append(
                        f"{name} transit time is ~{dur // 60} min — consider a closer cluster for no-car days."
                    )
                if result.get("walk_only"):
                    conflicts.append(
                        f"{name} returned walk-only routing; confirm distance is acceptable without a car."
                    )
        except Exception as exc:  # noqa: BLE001
            step["status"] = "error"
            step["error"] = str(exc)
            conflicts.append(f"Transit plan failed for {name}: {exc}")
        steps.append(step)

    reachable_n = sum(1 for r in routes if r.get("reachable"))
    notes = [
        f"Transit subagent validated {len(routes)} destination(s) from {city} "
        f"({reachable_n} reachable).",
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
            "label": f"{city} center",
            "meta": origin_meta,
        },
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
