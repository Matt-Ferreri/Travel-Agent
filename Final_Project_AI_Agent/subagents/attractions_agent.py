"""Destination / attractions subagent — looks up tourism sites via places tool."""
from __future__ import annotations

from typing import Any

from permissions.policy import check_tool
from tools.registry import execute_tool, lookup_closed_or_named_place
from tools.attraction_verification import annotate_attraction, enrich_places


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

    # Named closed/historical/synthetic or car-only places for verification/conflict checks.
    named_conflicts: list[str] = []
    for interest in interest_list:
        named = lookup_closed_or_named_place(city, interest)
        if not named:
            continue
        annotated = annotate_attraction(
            named,
            start_date=start_date,
            end_date=end_date,
            mode=places_result.get("mode", "fixture"),
        )
        already = {str(p.get("name", "")).lower() for p in places}
        name_l = str(annotated.get("name", "")).lower()
        should_surface = (
            annotated.get("is_historical")
            or annotated.get("is_operating") is False
            or annotated.get("is_synthetic")
        )
        if name_l not in already and should_surface:
            places.append(annotated)
            places_result["count"] = len(places)
        if transit_friendly_only and annotated.get("transit_friendly") is False:
            named_conflicts.append(
                f"{annotated.get('name')} is not transit-friendly; "
                "do not schedule it for no-car travelers."
            )

    # Live enrichment: Overpass hours + official-site prices for every place.
    # VERIFY_MODE=fixture (default) skips network for offline eval reproducibility.
    enrichment_summary: dict[str, Any] | None = None
    if start_date and end_date:
        places, enrichment_summary = enrich_places(
            places,
            start_date=start_date,
            end_date=end_date,
        )

    sources = sorted(
        {
            str(p.get("source_url"))
            for p in places
            if p.get("source_url")
        }
    )
    conflicts: list[str] = list(named_conflicts)
    closed = [
        p
        for p in places
        if (p.get("verification") or {}).get("operating_status") == "closed_or_historical"
        or p.get("is_operating") is False
        or p.get("is_historical")
    ]
    if closed:
        names = ", ".join(str(p.get("name")) for p in closed[:5])
        conflicts.append(
            f"Closed or historical venue(s) should not be scheduled as current visits: {names}."
        )
    if transit_friendly_only:
        car_only = [p for p in places if not p.get("transit_friendly", False)]
        if car_only:
            conflicts.append(
                "Some matched places are not transit-friendly despite the filter; prefer listed transit options."
            )
        names_lower = " ".join(str(p.get("name", "")).lower() for p in places)
        if "blue hills" in names_lower and not any("Blue Hills" in c for c in conflicts):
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
    if enrichment_summary:
        notes.append(
            "Verification enrichment "
            f"({enrichment_summary.get('verify_mode')}): "
            f"hours_ok={enrichment_summary.get('hours_ok')}/"
            f"{enrichment_summary.get('count')}, "
            f"prices_ok={enrichment_summary.get('prices_ok')}/"
            f"{enrichment_summary.get('count')}"
            f", price_checks={enrichment_summary.get('price_checks_attempted', 0)}/"
            f"{enrichment_summary.get('price_check_cap', '?')}"
            f", overpass_batch={enrichment_summary.get('overpass_batch', False)}. "
            "Treat unverified hours/prices as unknown — do not invent them."
        )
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
        "enrichment": enrichment_summary,
    }
