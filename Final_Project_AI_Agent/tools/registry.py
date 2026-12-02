"""Travel tools: live/fixture weather + OpenTripMap / local places + Transitous routing."""
from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
PLACES_FILE = DATA_DIR / "processed" / "places.json"
WEATHER_FIXTURE = DATA_DIR / "raw" / "open_meteo_boston_sample.json"
TRANSIT_FIXTURE = DATA_DIR / "raw" / "transitous_boston_sample.json"

OTM_BASE = "https://api.opentripmap.com/0.1/en/places"
OTM_USER_AGENT = "TravelAgent-M2/1.0"
TRANSIT_USER_AGENT = "TravelAgent-M2/1.0 (+https://github.com/; course project)"
TRANSITOUS_PLAN_URL = "https://api.transitous.org/api/v6/plan"
TRANSIT_ATTRIBUTION = (
    "Transit routing via Transitous (https://transitous.org/); "
    "data sources: https://transitous.org/sources/; © OpenStreetMap contributors"
)
# Match fixture OD pairs within ~1.1 km.
_FIXTURE_COORD_TOLERANCE_DEG = 0.01
_MAX_ITINERARIES = 2

CITY_COORDS = {
    "boston": (42.3601, -71.0589),
    "cambridge": (42.3736, -71.1097),
    "new york": (40.7128, -74.0060),
    "nyc": (40.7128, -74.0060),
    "chicago": (41.8781, -87.6298),
}

# Map user interests / categories → OpenTripMap "kinds" (OR logic).
INTEREST_TO_KINDS: dict[str, str] = {
    "museum": "museums",
    "museums": "museums",
    "art": "museums",
    "outdoors": "gardens_and_parks,natural",
    "outdoor": "gardens_and_parks,natural",
    "parks": "gardens_and_parks",
    "park": "gardens_and_parks",
    "kids": "museums,amusement_parks,zoos,aquariums",
    "kid": "museums,amusement_parks,zoos,aquariums",
    "family": "museums,amusement_parks,zoos,aquariums",
    "hiking": "natural",
    "hike": "natural",
    "walking": "historic,architecture,gardens_and_parks",
    "history": "historic,museums",
    "science": "museums",
    "entertainment": "theatres_and_entertainments,amusement_parks",
    "attraction": "interesting_places",
    "attractions": "interesting_places",
}

CATEGORY_TO_KINDS: dict[str, str] = {
    "museum": "museums",
    "park": "gardens_and_parks",
    "attraction": "interesting_places,amusements",
    "hike": "natural",
    "walking_tour": "historic,architecture",
}

_WEATHER_PARAMS = {
    "type": "object",
    "properties": {
        "city": {
            "type": "string",
            "description": "City name, e.g. Boston",
        },
        "forecast_days": {
            "type": "integer",
            "description": "Number of forecast days from today (1-7). Prefer start_date/end_date when known.",
            "minimum": 1,
            "maximum": 7,
        },
        "start_date": {
            "type": "string",
            "description": "Trip start date YYYY-MM-DD (resolved weekend or user-provided).",
        },
        "end_date": {
            "type": "string",
            "description": "Trip end date YYYY-MM-DD (resolved weekend or user-provided).",
        },
    },
    "required": ["city"],
    "additionalProperties": False,
}

_PLACES_PARAMS = {
    "type": "object",
    "properties": {
        "city": {
            "type": "string",
            "description": "City to search, e.g. Chicago or Boston",
        },
        "category": {
            "type": "string",
            "description": "Optional category: museum, park, attraction, hike, walking_tour",
        },
        "interests": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Optional interest keywords, e.g. museums, outdoors, kids. "
                "May also include a specific place name to verify."
            ),
        },
        "transit_friendly_only": {
            "type": "boolean",
            "description": "If true, only return places reachable without a car",
        },
        "include_synthetic": {
            "type": "boolean",
            "description": "If true, include synthetic/fictional trap records (fixture mode only)",
        },
        "start_date": {
            "type": "string",
            "description": "Trip start date YYYY-MM-DD for hours verification",
        },
        "end_date": {
            "type": "string",
            "description": "Trip end date YYYY-MM-DD for hours verification",
        },
    },
    "required": ["city"],
    "additionalProperties": False,
}

_TRANSIT_ROUTE_PARAMS = {
    "type": "object",
    "properties": {
        "from_lat": {"type": "number", "description": "Origin latitude"},
        "from_lon": {"type": "number", "description": "Origin longitude"},
        "to_lat": {"type": "number", "description": "Destination latitude"},
        "to_lon": {"type": "number", "description": "Destination longitude"},
        "depart_time": {
            "type": "string",
            "description": "Optional ISO-8601 departure time (Transitous live mode)",
        },
        "max_transfers": {
            "type": "integer",
            "description": "Optional max transfers (live mode)",
            "minimum": 0,
            "maximum": 8,
        },
        "destination_name": {
            "type": "string",
            "description": "Optional label for the destination (logs / fixture matching)",
        },
    },
    "required": ["from_lat", "from_lon", "to_lat", "to_lon"],
    "additionalProperties": False,
}

_TRANSIT_SUBAGENT_PARAMS = {
    "type": "object",
    "properties": {
        "city": {
            "type": "string",
            "description": "City used as default origin (geocoded city center)",
        },
        "destinations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "lat": {"type": "number"},
                    "lon": {"type": "number"},
                    "day": {
                        "type": ["integer", "string"],
                        "description": (
                            "Day index or date label. Same-day stops are ordered by "
                            "proximity and chained; each new day resets to city center."
                        ),
                    },
                    "date": {"type": "string", "description": "Optional ISO date day label"},
                },
                "required": ["lat", "lon"],
                "additionalProperties": True,
            },
            "description": (
                "Itinerary stops to validate. Within each day, stops are reordered by "
                "proximity and routed as previous → next (day start = city center). "
                "If omitted, looks up places via city + interests (capped)."
            ),
        },
        "interests": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Used when destinations are omitted to look up places",
        },
        "transit_friendly_only": {
            "type": "boolean",
            "description": "When looking up places, filter to transit_friendly only",
        },
        "max_destinations": {
            "type": "integer",
            "description": "Cap how many destinations to validate (default 5)",
            "minimum": 1,
            "maximum": 8,
        },
        "from_lat": {"type": "number", "description": "Override origin latitude"},
        "from_lon": {"type": "number", "description": "Override origin longitude"},
        "depart_time": {
            "type": "string",
            "description": "Optional ISO-8601 departure time",
        },
        "max_transfers": {
            "type": "integer",
            "description": "Optional max transfers",
            "minimum": 0,
            "maximum": 8,
        },
    },
    "required": ["city"],
    "additionalProperties": False,
}

# Exposed to the main LLM only (keeps Groq/OpenAI request payloads smaller).
# Low-level tools remain callable via execute_tool from subagents/tests.
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "weather_subagent",
            "description": (
                "Transportation/weather subagent. Returns a compact Open-Meteo forecast "
                "(via MCP). Use for destination weather."
            ),
            "parameters": _WEATHER_PARAMS,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "attractions_subagent",
            "description": (
                "Destination/attractions subagent. Returns tourism sites "
                "(OpenTripMap live or local fixture), sources, notes, and conflicts."
            ),
            "parameters": _PLACES_PARAMS,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "transit_subagent",
            "description": (
                "Public-transit logistics subagent. Reorders same-day stops by proximity, "
                "then validates chained travel times (city center → A → B → C; each new day "
                "resets to city center / from_lat-from_lon) via Transitous (live) or a Boston "
                "fixture. Use when transportation is no_car or transit_ok; pass lat/lon and "
                "optional day/date from attractions or the draft itinerary."
            ),
            "parameters": _TRANSIT_SUBAGENT_PARAMS,
        },
    },

    {
        "type": "function",
        "function": {
            "name": "validate_budget",
            "description": (
                "Calculate known travel expenses and compare them with "
                "the user's trip budget. Use after selecting attractions "
                "and estimating trip costs. Pass price_verified from "
                "attraction verification when available. Unverified or "
                "missing admissions keep status incomplete_estimate and "
                "within_budget_confirmed false — report price_labels."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "attractions": {
                        "type": "array",
                        "description": (
                            "Attractions selected for the itinerary. "
                            "Include price_verified=true only when verification "
                            "confirmed admission; otherwise leave false/omit."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "estimated_cost_usd": {
                                    "type": ["number", "null"]
                                },
                                "child_cost_usd": {
                                    "type": ["number", "null"]
                                },
                                "price_verified": {
                                    "type": "boolean",
                                    "description": (
                                        "True only when official/live verification "
                                        "confirmed the adult admission price."
                                    ),
                                },
                                "child_price_verified": {
                                    "type": "boolean",
                                    "description": (
                                        "True only when child admission was verified."
                                    ),
                                },
                                "price_source": {
                                    "type": "string",
                                    "description": (
                                        "Optional: verified | official | live_scrape "
                                        "for confirmed prices; omit for estimates."
                                    ),
                                },
                            },
                            "required": ["name", "estimated_cost_usd"]
                        }
                    },
                    "budget_usd": {
                        "type": "number",
                        "description": "Total trip budget in USD."
                    },
                    "adults": {
                        "type": "integer",
                        "default": 1
                    },
                    "children": {
                        "type": "integer",
                        "default": 0
                    },
                    "transportation_usd": {
                        "type": ["number", "null"],
                        "description": (
                            "Estimated total in USD. Use null when unknown; "
                            "use 0 only when confirmed free."
                        )
                    },
                    "food_usd": {
                        "type": ["number", "null"],
                        "description": (
                            "Estimated total in USD. Use null when unknown; "
                            "use 0 only when confirmed free."
                        )
                    },
                    "accommodation_usd": {
                        "type": ["number", "null"],
                        "description": (
                            "Estimated total in USD. Use null when unknown; "
                            "use 0 only when confirmed free."
                        )
                    }
                },
                "required": ["attractions", "budget_usd"],
                "additionalProperties": False
            }
        }
    },

    {
        "type": "function",
        "function": {
            "name": "validate_schedule",
            "description": (
                "Validate a proposed travel itinerary for overlapping activities, invalid "
                "visit times, and opening-hour violations. Flag missing opening hours "
                "instead of assuming availability. Pass official_schedule_status when "
                "attraction verification provided scheduled_open/scheduled_closed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "activities": {
                        "type": "array",
                        "description": "Scheduled itinerary activities.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "date": {"type": "string", "description": "YYYY-MM-DD"},
                                "start_time": {"type": "string", "description": "HH:MM"},
                                "end_time": {"type": "string", "description": "HH:MM"},
                                "opening_time": {"type": "string"},
                                "closing_time": {"type": "string"},
                                "official_schedule_status": {
                                    "type": "string",
                                    "description": "scheduled_open | scheduled_closed | unknown",
                                },
                                "date_specific_confirmed": {"type": "boolean"},
                            },
                            "required": ["name", "date", "start_time", "end_time"],
                        },
                    }
                },
                "required": ["activities"],
                "additionalProperties": False,
            },
        },
    },
]


def _load_places() -> list[dict[str, Any]]:
    if not PLACES_FILE.exists():
        raise FileNotFoundError(f"Places dataset missing: {PLACES_FILE}")
    data = json.loads(PLACES_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("places.json must be a JSON array")
    return data


def _normalize_city(city: str) -> str:
    return (city or "").strip().lower()


def _resolve_city_coords(city: str) -> tuple[float, float, dict[str, Any]]:
    """Return (lat, lon, meta). Uses local cache, then Open-Meteo geocoding (no key)."""
    city_key = _normalize_city(city)
    if city_key in CITY_COORDS:
        lat, lon = CITY_COORDS[city_key]
        return lat, lon, {"source": "local_cache", "query": city}

    query = urllib.parse.urlencode({"name": city.strip(), "count": 1, "language": "en", "format": "json"})
    url = f"https://geocoding-api.open-meteo.com/v1/search?{query}"
    payload = _http_get_json(url)
    results = payload.get("results") if isinstance(payload, dict) else None
    if not results:
        raise RuntimeError(f"Could not geocode city '{city}'")
    hit = results[0]
    lat = float(hit["latitude"])
    lon = float(hit["longitude"])
    return lat, lon, {
        "source": "open_meteo_geocoding",
        "source_url": url,
        "resolved_name": hit.get("name"),
        "country": hit.get("country"),
        "admin1": hit.get("admin1"),
        "query": city,
    }


def _http_get_json(url: str, timeout: int = 20) -> Any:
    request = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": OTM_USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _otm_api_key() -> str:
    return (os.getenv("OPENTRIPMAP_API_KEY") or "").strip()


def _kinds_for_query(category: str | None, interests: set[str]) -> str:
    kinds: list[str] = []
    if category:
        mapped = CATEGORY_TO_KINDS.get(category)
        if mapped:
            kinds.extend(mapped.split(","))
    for interest in interests:
        mapped = INTEREST_TO_KINDS.get(interest)
        if mapped:
            kinds.extend(mapped.split(","))
    # Deduplicate while preserving order.
    seen: set[str] = set()
    ordered: list[str] = []
    for kind in kinds:
        if kind not in seen:
            seen.add(kind)
            ordered.append(kind)
    return ",".join(ordered) if ordered else "museums,gardens_and_parks,interesting_places"


def _category_from_kinds(kinds: str) -> str:
    lower = (kinds or "").lower()
    if "museum" in lower:
        return "museum"
    if "park" in lower or "garden" in lower:
        return "park"
    if "natural" in lower or "view_point" in lower:
        return "hike"
    if "historic" in lower or "architecture" in lower:
        return "walking_tour"
    return "attraction"


def _interests_from_kinds(kinds: str) -> list[str]:
    lower = (kinds or "").lower()
    tags: list[str] = []
    if "museum" in lower:
        tags.append("museums")
    if any(k in lower for k in ("park", "garden", "natural", "beach")):
        tags.append("outdoors")
    if any(k in lower for k in ("zoo", "aquarium", "amusement", "child")):
        tags.append("kids")
    if "historic" in lower or "architecture" in lower:
        tags.append("history")
    return tags or ["attractions"]


def _source_url_from_detail(detail: dict[str, Any], xid: str) -> str:
    # Prefer non-Wikipedia citations; Wikipedia is a fallback so places are never dropped.
    official = detail.get("url")
    if isinstance(official, str) and official.strip().startswith("http"):
        return official.strip()
    sources = detail.get("sources") or {}
    if isinstance(sources, dict):
        for key in ("osm", "wikidata"):
            val = sources.get(key)
            if isinstance(val, str) and val.startswith("http"):
                return val
    otm = detail.get("otm")
    if isinstance(otm, str) and otm.strip():
        return otm.strip()
    wiki = detail.get("wikipedia")
    if isinstance(wiki, str) and wiki.strip():
        return wiki.strip()
    if isinstance(sources, dict):
        wiki_src = sources.get("wikipedia")
        if isinstance(wiki_src, str) and wiki_src.startswith("http"):
            return wiki_src
    return f"https://opentripmap.com/en/card/{xid}"


def _normalize_otm_place(
    city: str,
    item: dict[str, Any],
    detail: dict[str, Any] | None,
) -> dict[str, Any]:
    xid = str(item.get("xid") or (detail or {}).get("xid") or "")
    kinds = str(item.get("kinds") or (detail or {}).get("kinds") or "")
    point = item.get("point") or (detail or {}).get("point") or {}
    name = (
        str(item.get("name") or "").strip()
        or str((detail or {}).get("name") or "").strip()
        or xid
    )
    hours = "unknown"
    if detail:
        opening = detail.get("opening_hours")
        if isinstance(opening, str) and opening.strip():
            hours = opening.strip()
    return {
        "id": f"otm-{xid}" if xid else f"otm-{name.lower().replace(' ', '-')[:40]}",
        "name": name,
        "city": city,
        "category": _category_from_kinds(kinds),
        "lat": point.get("lat"),
        "lon": point.get("lon"),
        "estimated_cost_usd": None,
        "hours": hours,
        "transit_friendly": True,
        "kid_friendly": "kids" in _interests_from_kinds(kinds),
        "interests": _interests_from_kinds(kinds),
        "source_url": _source_url_from_detail(detail or {}, xid),
        "retrieved_at": date.today().isoformat(),
        "is_synthetic": False,
        "otm_xid": xid,
        "otm_kinds": kinds,
        "otm_rate": item.get("rate") if item.get("rate") is not None else (detail or {}).get("rate"),
        "notes": (
            "Live OpenTripMap result. Hours/prices may be incomplete — verify before travel. "
            "transit_friendly is assumed for urban center results."
        ),
    }


def _lookup_places_live(
    city: str,
    category: str | None,
    interests: set[str],
    transit_friendly_only: bool,
    limit: int = 12,
) -> dict[str, Any]:
    api_key = _otm_api_key()
    if not api_key:
        raise RuntimeError(
            "OPENTRIPMAP_API_KEY is missing. Add it to .env and set PLACES_MODE=live."
        )

    geoname_url = (
        f"{OTM_BASE}/geoname?"
        + urllib.parse.urlencode({"name": city, "apikey": api_key})
    )
    geo = _http_get_json(geoname_url)
    if not isinstance(geo, dict) or geo.get("status") != "OK":
        raise RuntimeError(f"OpenTripMap geoname lookup failed for '{city}': {geo}")

    lat = float(geo["lat"])
    lon = float(geo["lon"])
    kinds = _kinds_for_query(category, interests)
    # Urban attractions: ~8 km radius keeps results city-centered.
    radius_m = 8000
    radius_params = {
        "radius": radius_m,
        "lon": lon,
        "lat": lat,
        "kinds": kinds,
        "rate": "2",
        "format": "json",
        "limit": max(limit * 2, 20),
        "apikey": api_key,
    }
    radius_url = f"{OTM_BASE}/radius?{urllib.parse.urlencode(radius_params)}"
    raw_list = _http_get_json(radius_url)
    if not isinstance(raw_list, list):
        raise RuntimeError(f"Unexpected OpenTripMap radius response: {raw_list}")

    # Prefer named, higher-rated places.
    candidates = [
        item
        for item in raw_list
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    candidates.sort(key=lambda x: (-int(x.get("rate") or 0), str(x.get("name"))))
    candidates = candidates[:limit]

    places: list[dict[str, Any]] = []
    detail_errors: list[str] = []
    for item in candidates:
        xid = str(item.get("xid") or "")
        detail: dict[str, Any] | None = None
        if xid:
            try:
                detail_url = (
                    f"{OTM_BASE}/xid/{urllib.parse.quote(xid)}?"
                    + urllib.parse.urlencode({"apikey": api_key})
                )
                payload = _http_get_json(detail_url)
                if isinstance(payload, dict):
                    detail = payload
            except Exception as exc:  # noqa: BLE001 — keep list usable if one detail fails
                detail_errors.append(f"{xid}: {exc}")
        place = _normalize_otm_place(city, item, detail)
        if transit_friendly_only and not place.get("transit_friendly", False):
            continue
        places.append(place)

    return {
        "city": city,
        "count": len(places),
        "filters": {
            "category": category,
            "interests": sorted(interests),
            "transit_friendly_only": transit_friendly_only,
            "include_synthetic": False,
            "kinds": kinds,
        },
        "mode": "live",
        "is_fixture": False,
        "source": "OpenTripMap",
        "source_url": radius_url.split("&apikey=")[0] + "&apikey=REDACTED",
        "geoname": {
            "name": geo.get("name"),
            "country": geo.get("country"),
            "lat": lat,
            "lon": lon,
        },
        "places": places,
        "note": (
            "Live OpenTripMap results. Ticket prices are usually unavailable from this API; "
            "verify hours and transit before travel."
            + (f" Detail fetch warnings: {len(detail_errors)}." if detail_errors else "")
        ),
    }


def _parse_optional_day(raw: Any) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError as exc:
        raise ValueError(f"Invalid date '{raw}'; use YYYY-MM-DD") from exc


def get_weather(
    city: str,
    forecast_days: int = 3,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    from utils.dates import align_fixture_daily_to_window, filter_daily_to_window

    city_key = _normalize_city(city)
    if not city_key:
        raise ValueError("city is required")
    start = _parse_optional_day(start_date)
    end = _parse_optional_day(end_date)
    if (start and not end) or (end and not start):
        raise ValueError("start_date and end_date must be provided together")
    if start and end and end < start:
        start, end = end, start

    if start and end:
        days = max(1, min(7, (end - date.today()).days + 1))
        # Always fetch enough days to reach the trip end when it is still ahead.
        days = max(days, (end - start).days + 1, int(forecast_days or 1))
        days = max(1, min(7, days))
    else:
        days = int(forecast_days or 3)
        days = max(1, min(7, days))

    window_meta = {
        "start_date": start.isoformat() if start else None,
        "end_date": end.isoformat() if end else None,
    }

    mode = os.getenv("WEATHER_MODE", "fixture").lower()
    if mode != "live":
        fixture = json.loads(WEATHER_FIXTURE.read_text(encoding="utf-8"))
        daily = fixture.get("daily")
        if start and end:
            daily = align_fixture_daily_to_window(daily, start, end)
        return {
            "city": city,
            "mode": "fixture",
            "source_url": fixture.get("source_url"),
            "retrieved_at": fixture.get("retrieved_at"),
            "is_fixture": True,
            "daily": daily,
            "trip_window": window_meta,
            "note": "Using offline weather fixture. Set WEATHER_MODE=live for Open-Meteo.",
        }

    try:
        lat, lon, geo_meta = _resolve_city_coords(city)
    except Exception as exc:
        fixture = json.loads(WEATHER_FIXTURE.read_text(encoding="utf-8"))
        daily = fixture.get("daily")
        if start and end:
            daily = align_fixture_daily_to_window(daily, start, end)
        return {
            "city": city,
            "mode": "fixture_fallback",
            "error": f"Geocoding failed: {exc}",
            "source_url": fixture.get("source_url"),
            "daily": daily,
            "trip_window": window_meta,
            "is_fixture": True,
        }

    query = urllib.parse.urlencode(
        {
            "latitude": lat,
            "longitude": lon,
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": days,
        }
    )
    url = f"https://api.open-meteo.com/v1/forecast?{query}"
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": "TravelAgent-M2/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        fixture = json.loads(WEATHER_FIXTURE.read_text(encoding="utf-8"))
        daily = fixture.get("daily")
        if start and end:
            daily = align_fixture_daily_to_window(daily, start, end)
        return {
            "city": city,
            "mode": "fixture_fallback",
            "error": f"Live Open-Meteo failed: {exc}",
            "source_url": fixture.get("source_url"),
            "daily": daily,
            "trip_window": window_meta,
            "is_fixture": True,
        }

    daily = payload.get("daily")
    if start and end:
        daily = filter_daily_to_window(daily, start, end)

    return {
        "city": city,
        "mode": "live",
        "source_url": url,
        "latitude": lat,
        "longitude": lon,
        "geocode": geo_meta,
        "daily": daily,
        "trip_window": window_meta,
        "is_fixture": False,
    }


def _lookup_places_fixture(
    city: str,
    category: str | None,
    interests: set[str],
    transit_friendly_only: bool,
    include_synthetic: bool,
) -> dict[str, Any]:
    city_key = _normalize_city(city)
    places = _load_places()
    matched: list[dict[str, Any]] = []
    for place in places:
        place_city = str(place.get("city", "")).lower()
        # Treat Cambridge as Boston metro for demo searches.
        city_ok = place_city == city_key or (
            city_key == "boston" and place_city in {"boston", "cambridge"}
        )
        if not city_ok:
            continue
        if not include_synthetic and place.get("is_synthetic"):
            continue
        # Closed/historical venues stay out of default recommendations.
        if place.get("is_operating") is False or place.get("is_historical"):
            continue
        if category and str(place.get("category", "")).lower() != category:
            continue
        if transit_friendly_only and not place.get("transit_friendly", False):
            continue
        if interests:
            tags = {str(t).lower() for t in place.get("interests", [])}
            if tags.isdisjoint(interests):
                continue
        matched.append(place)

    available = sorted({str(p.get("city", "")).lower() for p in places if p.get("city")})
    note = "Local curated dataset (PLACES_MODE=fixture). Verify hours/prices before travel."
    if not matched:
        note += (
            f" No matches for '{city}'. Fixture cities: {available}. "
            "Set PLACES_MODE=live and OPENTRIPMAP_API_KEY for any-city OpenTripMap lookups."
        )

    return {
        "city": city,
        "count": len(matched),
        "filters": {
            "category": category,
            "interests": sorted(interests),
            "transit_friendly_only": transit_friendly_only,
            "include_synthetic": include_synthetic,
        },
        "mode": "fixture",
        "is_fixture": True,
        "source": str(PLACES_FILE),
        "places": matched,
        "note": note,
    }


def lookup_closed_or_named_place(city: str, name_query: str) -> dict[str, Any] | None:
    """Fetch a closed/historical/synthetic fixture place by name for verification tests."""
    city_key = _normalize_city(city)
    needle = (name_query or "").strip().lower()
    if not city_key or not needle:
        return None
    for place in _load_places():
        place_city = str(place.get("city", "")).lower()
        city_ok = place_city == city_key or (
            city_key == "boston" and place_city in {"boston", "cambridge"}
        )
        if not city_ok:
            continue
        if needle in str(place.get("name", "")).lower():
            return place
    return None


def lookup_places(
    city: str,
    category: str | None = None,
    interests: list[str] | None = None,
    transit_friendly_only: bool = False,
    include_synthetic: bool = False,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    city_key = _normalize_city(city)
    if not city_key:
        raise ValueError("city is required")

    interest_set = {i.strip().lower() for i in (interests or []) if i and i.strip()}
    category_key = (category or "").strip().lower() or None
    mode = os.getenv("PLACES_MODE", "fixture").lower()

    if mode == "live":
        try:
            return _lookup_places_live(
                city=city.strip(),
                category=category_key,
                interests=interest_set,
                transit_friendly_only=transit_friendly_only,
            )
        except (RuntimeError, urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError) as exc:
            fallback = _lookup_places_fixture(
                city=city,
                category=category_key,
                interests=interest_set,
                transit_friendly_only=transit_friendly_only,
                include_synthetic=include_synthetic,
            )
            fallback["mode"] = "fixture_fallback"
            fallback["error"] = f"Live OpenTripMap failed: {exc}"
            fallback["note"] = (
                f"OpenTripMap live lookup failed ({exc}). "
                + str(fallback.get("note", ""))
            )
            return fallback

    return _lookup_places_fixture(
        city=city,
        category=category_key,
        interests=interest_set,
        transit_friendly_only=transit_friendly_only,
        include_synthetic=include_synthetic,
    )


def _normalize_interests(raw: Any) -> list[str]:
    interests = raw or []
    if isinstance(interests, str):
        interests = [x.strip() for x in interests.split(",") if x.strip()]
    if not isinstance(interests, list):
        raise ValueError("interests must be a list of strings")
    return interests


def _coord_close(a_lat: float, a_lon: float, b_lat: float, b_lon: float, tol: float = _FIXTURE_COORD_TOLERANCE_DEG) -> bool:
    return abs(a_lat - b_lat) <= tol and abs(a_lon - b_lon) <= tol


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _compact_leg(leg: dict[str, Any]) -> dict[str, Any]:
    mode = str(leg.get("mode") or leg.get("transportMode") or "UNKNOWN").upper()
    route = leg.get("route") or leg.get("routeShortName") or leg.get("displayName")
    if isinstance(route, dict):
        route = route.get("shortName") or route.get("name") or route.get("displayName")
    from_place = leg.get("from") or {}
    to_place = leg.get("to") or {}
    from_name = from_place.get("name") if isinstance(from_place, dict) else from_place
    to_name = to_place.get("name") if isinstance(to_place, dict) else to_place
    duration = leg.get("duration_sec")
    if duration is None:
        duration = leg.get("duration")
    try:
        duration_sec = int(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_sec = None
    return {
        "mode": mode,
        "route": route,
        "from": from_name,
        "to": to_name,
        "duration_sec": duration_sec,
    }


def _normalize_itinerary(itin: dict[str, Any]) -> dict[str, Any]:
    legs_raw = itin.get("legs") or []
    legs = [_compact_leg(leg) for leg in legs_raw if isinstance(leg, dict)]
    duration = itin.get("duration_sec", itin.get("duration"))
    try:
        duration_sec = int(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_sec = None
    transfers = itin.get("transfers")
    if transfers is None:
        transit_legs = [leg for leg in legs if leg.get("mode") not in {"WALK", "BIKE", "CAR", "FLEX"}]
        transfers = max(0, len(transit_legs) - 1) if transit_legs else 0
    return {
        "duration_sec": duration_sec,
        "transfers": int(transfers) if transfers is not None else 0,
        "legs": legs,
    }


def _route_result(
    *,
    ok: bool,
    reachable: bool,
    from_lat: float,
    from_lon: float,
    to_lat: float,
    to_lon: float,
    mode: str,
    itineraries: list[dict[str, Any]],
    source: str,
    attribution: str,
    is_fixture: bool,
    destination_name: str | None = None,
    note: str | None = None,
    error: str | None = None,
    walk_only: bool = False,
) -> dict[str, Any]:
    best = itineraries[0] if itineraries else None
    return {
        "ok": ok,
        "reachable": reachable,
        "walk_only": walk_only,
        "from": {"lat": from_lat, "lon": from_lon},
        "to": {
            "lat": to_lat,
            "lon": to_lon,
            **({"name": destination_name} if destination_name else {}),
        },
        "duration_sec": (best or {}).get("duration_sec"),
        "transfers": (best or {}).get("transfers"),
        "itineraries": itineraries[:_MAX_ITINERARIES],
        "legs": (best or {}).get("legs") or [],
        "mode": mode,
        "is_fixture": is_fixture,
        "source": source,
        "attribution": attribution,
        "destination_name": destination_name,
        "note": note,
        "error": error,
    }


def _plan_transit_fixture(
    from_lat: float,
    from_lon: float,
    to_lat: float,
    to_lon: float,
    destination_name: str | None = None,
) -> dict[str, Any]:
    fixture = json.loads(TRANSIT_FIXTURE.read_text(encoding="utf-8"))
    routes = fixture.get("routes") or []
    best: dict[str, Any] | None = None
    best_dist = float("inf")
    for route in routes:
        if not isinstance(route, dict):
            continue
        dest = route.get("to") or {}
        origin = route.get("from") or {}
        try:
            d_lat, d_lon = float(dest["lat"]), float(dest["lon"])
            o_lat, o_lon = float(origin["lat"]), float(origin["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if not _coord_close(from_lat, from_lon, o_lat, o_lon):
            continue
        dist = _haversine_m(to_lat, to_lon, d_lat, d_lon)
        name_hit = False
        if destination_name and dest.get("name"):
            name_hit = destination_name.strip().lower() in str(dest.get("name")).lower()
        if dist < best_dist or (name_hit and dist < best_dist + 500):
            best_dist = dist
            best = route

    if best is None or best_dist > 1500:
        # Preserve explicit unreachable destinations even when the origin is a prior
        # stop (chained routing) rather than the fixture's city-center origin.
        for route in routes:
            if not isinstance(route, dict) or route.get("reachable") is not False:
                continue
            dest = route.get("to") or {}
            try:
                d_lat, d_lon = float(dest["lat"]), float(dest["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            name_hit = False
            if destination_name and dest.get("name"):
                name_hit = destination_name.strip().lower() in str(dest.get("name")).lower()
            if name_hit or _coord_close(to_lat, to_lon, d_lat, d_lon):
                return _route_result(
                    ok=True,
                    reachable=False,
                    from_lat=from_lat,
                    from_lon=from_lon,
                    to_lat=to_lat,
                    to_lon=to_lon,
                    mode="fixture",
                    itineraries=[],
                    source=str(TRANSIT_FIXTURE),
                    attribution=str(fixture.get("attribution") or TRANSIT_ATTRIBUTION),
                    is_fixture=True,
                    destination_name=destination_name or dest.get("name"),
                    note=route.get("note"),
                )

        # Offline fixture coverage is sparse: do not fail closed on missing OD pairs
        # (that would spam false conflicts). Live Transitous validates for real.
        crow_m = _haversine_m(from_lat, from_lon, to_lat, to_lon)
        assumed_sec = int(max(300, crow_m / 1.2))  # rough transit+walk estimate
        return _route_result(
            ok=True,
            reachable=True,
            from_lat=from_lat,
            from_lon=from_lon,
            to_lat=to_lat,
            to_lon=to_lon,
            mode="fixture",
            itineraries=[
                {
                    "duration_sec": assumed_sec,
                    "transfers": 0,
                    "legs": [
                        {
                            "mode": "TRANSIT",
                            "route": "fixture-assumed",
                            "from": "origin",
                            "to": destination_name or "destination",
                            "duration_sec": assumed_sec,
                        }
                    ],
                }
            ],
            source=str(TRANSIT_FIXTURE),
            attribution=str(fixture.get("attribution") or TRANSIT_ATTRIBUTION),
            is_fixture=True,
            destination_name=destination_name,
            note=(
                "No exact OD pair in the Boston transit fixture; assumed reachable for offline demo. "
                "Set TRANSIT_MODE=live for Transitous validation."
            ),
        )

    reachable = bool(best.get("reachable"))
    itineraries: list[dict[str, Any]] = []
    if reachable:
        itineraries.append(
            {
                "duration_sec": best.get("duration_sec"),
                "transfers": best.get("transfers") or 0,
                "legs": [
                    _compact_leg(leg) if isinstance(leg, dict) else leg
                    for leg in (best.get("legs") or [])
                ],
            }
        )
    legs = itineraries[0]["legs"] if itineraries else []
    walk_only = bool(legs) and all(str(leg.get("mode", "")).upper() == "WALK" for leg in legs)
    return _route_result(
        ok=True,
        reachable=reachable,
        from_lat=from_lat,
        from_lon=from_lon,
        to_lat=to_lat,
        to_lon=to_lon,
        mode="fixture",
        itineraries=itineraries,
        source=str(TRANSIT_FIXTURE),
        attribution=str(fixture.get("attribution") or TRANSIT_ATTRIBUTION),
        is_fixture=True,
        destination_name=destination_name or (best.get("to") or {}).get("name"),
        note=best.get("note"),
        walk_only=walk_only and reachable,
    )


def _plan_transit_live(
    from_lat: float,
    from_lon: float,
    to_lat: float,
    to_lon: float,
    depart_time: str | None = None,
    max_transfers: int | None = None,
    destination_name: str | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "fromPlace": f"{from_lat},{from_lon}",
        "toPlace": f"{to_lat},{to_lon}",
        "detailedTransfers": "false",
        "numItineraries": str(_MAX_ITINERARIES),
    }
    if depart_time:
        params["time"] = str(depart_time)
    if max_transfers is not None:
        params["maxTransfers"] = int(max_transfers)
    url = f"{TRANSITOUS_PLAN_URL}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": TRANSIT_USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=25) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    raw_itins = list(payload.get("itineraries") or []) if isinstance(payload, dict) else []
    itineraries = [_normalize_itinerary(itin) for itin in raw_itins if isinstance(itin, dict)]
    itineraries = [itin for itin in itineraries if itin.get("duration_sec") is not None or itin.get("legs")]

    # Prefer itineraries that include a transit leg; fall back to walk-only.
    transit_itins = [
        itin
        for itin in itineraries
        if any(str(leg.get("mode", "")).upper() not in {"WALK", "BIKE", "CAR", "FLEX"} for leg in itin.get("legs") or [])
    ]
    chosen = transit_itins or itineraries
    walk_only = bool(chosen) and not transit_itins
    crow_m = _haversine_m(from_lat, from_lon, to_lat, to_lon)
    # Long walk-only legs are treated as not practically transit-reachable.
    reachable = bool(chosen) and not (walk_only and crow_m > 2000)

    return _route_result(
        ok=True,
        reachable=reachable,
        from_lat=from_lat,
        from_lon=from_lon,
        to_lat=to_lat,
        to_lon=to_lon,
        mode="live",
        itineraries=chosen[:_MAX_ITINERARIES],
        source="Transitous",
        attribution=TRANSIT_ATTRIBUTION,
        is_fixture=False,
        destination_name=destination_name,
        note=(
            "Live Transitous MOTIS plan. Verify schedules before travel."
            + (" Walk-only result beyond 2 km — flag for no-car travelers." if walk_only and crow_m > 2000 else "")
            + (" Walk-only short hop." if walk_only and crow_m <= 2000 else "")
        ),
        walk_only=walk_only,
    )


def plan_transit_route(
    from_lat: float,
    from_lon: float,
    to_lat: float,
    to_lon: float,
    depart_time: str | None = None,
    max_transfers: int | None = None,
    destination_name: str | None = None,
) -> dict[str, Any]:
    """Plan a public-transit route (Transitous live or Boston fixture)."""
    try:
        from_lat_f = float(from_lat)
        from_lon_f = float(from_lon)
        to_lat_f = float(to_lat)
        to_lon_f = float(to_lon)
    except (TypeError, ValueError) as exc:
        raise ValueError("from_lat, from_lon, to_lat, to_lon must be numbers") from exc

    mode = os.getenv("TRANSIT_MODE", "fixture").lower()
    if mode != "live":
        return _plan_transit_fixture(
            from_lat_f,
            from_lon_f,
            to_lat_f,
            to_lon_f,
            destination_name=destination_name,
        )

    try:
        return _plan_transit_live(
            from_lat_f,
            from_lon_f,
            to_lat_f,
            to_lon_f,
            depart_time=depart_time,
            max_transfers=max_transfers,
            destination_name=destination_name,
        )
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        fallback = _plan_transit_fixture(
            from_lat_f,
            from_lon_f,
            to_lat_f,
            to_lon_f,
            destination_name=destination_name,
        )
        fallback["mode"] = "fixture_fallback"
        fallback["error"] = f"Live Transitous failed: {exc}"
        fallback["note"] = (
            f"Transitous live plan failed ({exc}). "
            + str(fallback.get("note") or "Using Boston transit fixture.")
        )
        return fallback


def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "weather_subagent":
        from subagents.weather_agent import run_weather_subagent

        return run_weather_subagent(
            city=str(args.get("city", "")),
            forecast_days=int(args.get("forecast_days") or 3),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
        )
    if name == "attractions_subagent":
        from subagents.attractions_agent import run_attractions_subagent

        return run_attractions_subagent(
            city=str(args.get("city", "")),
            category=args.get("category"),
            interests=_normalize_interests(args.get("interests")),
            transit_friendly_only=bool(args.get("transit_friendly_only", False)),
            include_synthetic=bool(args.get("include_synthetic", False)),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
        )
    if name == "transit_subagent":
        from subagents.transit_agent import run_transit_subagent

        return run_transit_subagent(
            city=str(args.get("city", "")),
            destinations=args.get("destinations"),
            interests=_normalize_interests(args.get("interests")),
            transit_friendly_only=bool(args.get("transit_friendly_only", False)),
            max_destinations=int(args.get("max_destinations") or 5),
            from_lat=args.get("from_lat"),
            from_lon=args.get("from_lon"),
            depart_time=args.get("depart_time"),
            max_transfers=args.get("max_transfers"),
        )
    if name == "mcp_get_weather":
        from mcp_integration.client import call_mcp_weather

        return call_mcp_weather(
            city=str(args.get("city", "")),
            forecast_days=int(args.get("forecast_days") or 3),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
        )
    if name == "get_weather":
        return get_weather(
            city=str(args.get("city", "")),
            forecast_days=int(args.get("forecast_days") or 3),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
        )
    if name == "lookup_places":
        return lookup_places(
            city=str(args.get("city", "")),
            category=args.get("category"),
            interests=_normalize_interests(args.get("interests")),
            transit_friendly_only=bool(args.get("transit_friendly_only", False)),
            include_synthetic=bool(args.get("include_synthetic", False)),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
        )
    if name == "plan_transit_route":
        max_transfers = args.get("max_transfers")
        return plan_transit_route(
            from_lat=float(args["from_lat"]),
            from_lon=float(args["from_lon"]),
            to_lat=float(args["to_lat"]),
            to_lon=float(args["to_lon"]),
            depart_time=args.get("depart_time"),
            max_transfers=int(max_transfers) if max_transfers is not None else None,
            destination_name=args.get("destination_name"),
        )
    if name == "validate_budget":
        from tools.budget_validator import validate_budget

        return validate_budget(**args)

    if name == "validate_schedule":
        from tools.schedule_validator import validate_schedule

        return validate_schedule(
            activities=args["activities"]
        )

    raise ValueError(f"Unknown tool: {name}")

