"""Destination / attractions subagent — looks up tourism sites via places tool."""
from __future__ import annotations

from typing import Any

from permissions.policy import check_tool
from tools.registry import execute_tool
from tools.attraction_verification import annotate_attraction, verify_mfa_hours, verify_mfa_prices


def run_attractions_subagent(
    city: str,
    interests: list[str] | None = None,
    category: str | None = None,
    transit_friendly_only: bool = False,
    include_synthetic: bool = False,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Delegate destination research; uses lookup_places (OpenTripMap or fixture)."""
    city = (city or "").strip()
    if not city:
        return {
            "subagent": "attractions",
            "status": "error",
            "error": "city is required",
            "steps": [],
            "places": [],
            "sources": [],
        }

    interest_list = [str(i).strip() for i in (interests or []) if str(i).strip()]
    tool_name = "lookup_places"
    args = {
        "city": city,
        "interests": interest_list,
        "category": category,
        "transit_friendly_only": bool(transit_friendly_only),
        "include_synthetic": bool(include_synthetic),
        "start_date": start_date,
        "end_date": end_date,
    }
    decision = check_tool(tool_name)
    step: dict[str, Any] = {
        "tool": tool_name,
        "permission": decision.status,
        "input": {k: v for k, v in args.items() if v not in (None, [], "")},
    }
    if decision.status != "allowed":
        step["status"] = decision.status
        step["error"] = decision.reason
        return {
            "subagent": "attractions",
            "status": decision.status,
            "city": city,
            "error": decision.reason,
            "steps": [step],
            "places": [],
            "sources": [],
            "notes": "Attractions subagent blocked by permission policy.",
            "conflicts": [],
        }

    try:
        places_result = execute_tool(tool_name, args)
        step["status"] = "ok"
        step["result_summary"] = {
            "count": places_result.get("count"),
            "mode": places_result.get("mode"),
            "is_fixture": places_result.get("is_fixture"),
        }
    except Exception as exc:  # noqa: BLE001
        step["status"] = "error"
        step["error"] = str(exc)
        return {
            "subagent": "attractions",
            "status": "error",
            "city": city,
            "error": str(exc),
            "steps": [step],
            "places": [],
            "sources": [],
            "conflicts": [],
        }

    places = [
        annotate_attraction(
            place,
            start_date=start_date,
            end_date=end_date,
            mode=places_result.get("mode", "fixture"),
        )
        for place in (places_result.get("places") or [])
    ]

    # Verify MFA's published hours against the official website.
    if start_date and end_date:
        for place in places:
            if "museum of fine arts" in place.get("name", "").lower():
                live_check = verify_mfa_hours(start_date, end_date)

                price_check = verify_mfa_prices()
                place["verification"]["official_price_check"] = price_check
                place["verification"]["price_verified"] = (
                    price_check["price_verified"]
                )

                if price_check["price_verified"]:
                    place["estimated_cost_usd"] = (
                        price_check["prices_usd"]["adults"]
                    )
                    place["verification"]["verification_status"] = (
                        "hours_and_price_verified"
                        if place["verification"]["hours_verified"]
                        else "price_only_verified"
                    )

                place["verification"]["official_hours_check"] = live_check
                place["verification"]["hours_verified"] = (
                    live_check["hours_verified"]
                )

                if live_check["hours_verified"]:
                    statuses = [
                        item["status"]
                        for item in live_check["dates"].values()
                    ]

                    if statuses and all(
                        status == "scheduled_open"
                        for status in statuses
                    ):
                        schedule_status = "scheduled_open"
                    elif "scheduled_closed" in statuses:
                        schedule_status = "scheduled_closed"
                    else:
                        schedule_status = "unknown"

                    place["verification"]["open_on_requested_dates"] = (
                        schedule_status
                    )
                    place["verification"]["verification_status"] = (
                        "hours_and_price_verified"
                        if place["verification"]["hours_verified"]
                        and place["verification"]["price_verified"]
                        else "hours_only_verified"
                    )

    sources = sorted(
        {
            str(p.get("source_url"))
            for p in places
            if p.get("source_url")
        }
    )
    conflicts: list[str] = []
    if transit_friendly_only:
        car_only = [p for p in places if not p.get("transit_friendly", False)]
        if car_only:
            conflicts.append(
                "Some matched places are not transit-friendly despite the filter; prefer listed transit options."
            )
        # Surface known car-oriented names when user asked no-car (dataset conflict helper).
        names_lower = " ".join(str(p.get("name", "")).lower() for p in places)
        if "blue hills" in names_lower:
            conflicts.append(
                "Blue Hills Reservation overlook hike is typically car-oriented; flag for no-car travelers."
            )

    notes = [
        f"Attractions subagent returned {len(places)} place(s) via {places_result.get('mode', 'unknown')} places lookup.",
    ]
    if places_result.get("note"):
        notes.append(str(places_result["note"]))
    if places_result.get("error"):
        notes.append(f"Tool reported: {places_result.get('error')}")
    if not places:
        notes.append("No matching attractions found — do not invent venues.")

    return {
        "subagent": "attractions",
        "status": "ok",
        "city": city,
        "tool_used": tool_name,
        "count": places_result.get("count", len(places)),
        "places": places,
        "sources": sources,
        "filters": places_result.get("filters"),
        "mode": places_result.get("mode"),
        "is_fixture": places_result.get("is_fixture"),
        "source": places_result.get("source"),
        "steps": [step],
        "notes": " ".join(notes),
        "conflicts": conflicts,
    }
