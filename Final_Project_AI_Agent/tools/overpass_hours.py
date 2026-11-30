"""OSM Overpass opening_hours lookup for attraction enrichment."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
OVERPASS_FIXTURE = DATA_DIR / "raw" / "overpass_boston_sample.json"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_USER_AGENT = "TravelAgent-M2/1.0 (course project; hours enrichment)"
OSM_ATTRIBUTION = "© OpenStreetMap contributors (https://www.openstreetmap.org/copyright)"

_DAY_ALIASES = {
    "mo": 0,
    "tu": 1,
    "we": 2,
    "th": 3,
    "fr": 4,
    "sa": 5,
    "su": 6,
}
_DAY_NAMES = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]


def _normalize_name(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _day_range(start: int, end: int) -> list[int]:
    if start <= end:
        return list(range(start, end + 1))
    return list(range(start, 7)) + list(range(0, end + 1))


def _parse_day_token(token: str) -> list[int] | None:
    token = token.strip().lower()
    if not token:
        return None
    if "-" in token:
        left, right = token.split("-", 1)
        if left in _DAY_ALIASES and right in _DAY_ALIASES:
            return _day_range(_DAY_ALIASES[left], _DAY_ALIASES[right])
        return None
    if token in _DAY_ALIASES:
        return [_DAY_ALIASES[token]]
    return None


def _parse_time_range(token: str) -> tuple[str, str] | None:
    token = token.strip()
    match = re.fullmatch(r"(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})", token)
    if not match:
        return None
    return match.group(1), match.group(2)


def parse_opening_hours_weekly(rule: str) -> dict[int, list[tuple[str, str]] | None] | None:
    """
    Conservative parser for common OSM opening_hours patterns.

    Returns weekday(0=Mon)..(6=Sun) -> list of (open, close) HH:MM pairs, or None if closed.
    Returns None (outer) when the rule is too complex / unrecognized.
    """
    text = (rule or "").strip()
    if not text:
        return None
    if text.lower() in {"24/7", "open 24/7"}:
        return {d: [("00:00", "24:00")] for d in range(7)}

    # Reject rules we cannot safely interpret.
    lowered = text.lower()
    if any(
        bad in lowered
        for bad in (
            "ph",
            "sh",
            "year",
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
            "week",
            "+",
            "sunrise",
            "sunset",
            "||",
        )
    ):
        return None

    weekly: dict[int, list[tuple[str, str]] | None] = {d: None for d in range(7)}
    # Default: if a rule has no day prefix, apply to all days (OSM convention for single span).
    chunks = [c.strip() for c in text.split(";") if c.strip()]
    if not chunks:
        return None

    recognized_any = False
    for chunk in chunks:
        chunk_l = chunk.lower().strip()
        if chunk_l in {"closed", "off"}:
            # Ambiguous without day prefix — treat as all closed only if alone.
            if len(chunks) == 1:
                return {d: None for d in range(7)}
            return None

        # e.g. "Mo-Fr 09:00-17:00" or "Sa,Su 10:00-16:00" or "Mo off"
        parts = chunk.split()
        if len(parts) < 2:
            # Bare time range → all days
            times = _parse_time_range(chunk)
            if not times:
                return None
            for d in range(7):
                weekly[d] = [times]
            recognized_any = True
            continue

        day_part = parts[0]
        rest = " ".join(parts[1:]).strip()
        days: list[int] = []
        for token in day_part.split(","):
            parsed_days = _parse_day_token(token)
            if parsed_days is None:
                # Maybe the whole chunk is a time with no days
                times = _parse_time_range(chunk)
                if times:
                    for d in range(7):
                        weekly[d] = [times]
                    recognized_any = True
                    days = []
                    break
                return None
            days.extend(parsed_days)
        if not days and recognized_any:
            continue
        if not days:
            return None

        if rest.lower() in {"off", "closed"}:
            for d in days:
                weekly[d] = None
            recognized_any = True
            continue

        intervals: list[tuple[str, str]] = []
        for span in rest.split(","):
            times = _parse_time_range(span)
            if not times:
                return None
            intervals.append(times)
        for d in days:
            existing = weekly.get(d) or []
            weekly[d] = existing + intervals
        recognized_any = True

    if not recognized_any:
        return None
    # If some days never mentioned, leave as None (closed/unknown). OSM often omits closed days.
    return weekly


def _format_hours(intervals: list[tuple[str, str]] | None) -> str:
    if not intervals:
        return "Closed"
    return ", ".join(f"{a}-{b}" for a, b in intervals)


def evaluate_opening_hours_window(
    rule: str,
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    """Map an opening_hours rule onto each date in [start_date, end_date]."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if end < start:
        raise ValueError("end_date cannot precede start_date")

    result: dict[str, Any] = {
        "hours_verified": False,
        "date_specific_confirmed": False,
        "dates": {},
        "status": "unknown",
        "opening_hours_raw": rule,
        "parse_ok": False,
    }
    weekly = parse_opening_hours_weekly(rule)
    if weekly is None:
        return result

    result["parse_ok"] = True
    result["hours_verified"] = True
    current = start
    while current <= end:
        # Python weekday: Mon=0 .. Sun=6 — matches our map.
        intervals = weekly.get(current.weekday())
        published = _format_hours(intervals)
        result["dates"][current.isoformat()] = {
            "weekday": _DAY_NAMES[current.weekday()],
            "hours": published,
            "status": "scheduled_closed" if published == "Closed" else "scheduled_open",
        }
        current += timedelta(days=1)

    result["status"] = "regular_schedule_checked"
    return result


def _element_center(el: dict[str, Any]) -> tuple[float, float] | None:
    if "lat" in el and "lon" in el:
        try:
            return float(el["lat"]), float(el["lon"])
        except (TypeError, ValueError):
            return None
    center = el.get("center") or {}
    try:
        return float(center["lat"]), float(center["lon"])
    except (KeyError, TypeError, ValueError):
        return None


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    from math import asin, cos, radians, sin, sqrt

    r = 6371000.0
    p1, p2 = radians(lat1), radians(lat2)
    dp = radians(lat2 - lat1)
    dl = radians(lon2 - lon1)
    a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * r * asin(sqrt(a))


def select_best_overpass_element(
    elements: list[dict[str, Any]],
    *,
    lat: float,
    lon: float,
    name: str | None = None,
) -> dict[str, Any] | None:
    """Prefer named + opening_hours matches closest to the query point."""
    needle = _normalize_name(name)
    scored: list[tuple[float, dict[str, Any]]] = []
    for el in elements:
        if not isinstance(el, dict):
            continue
        tags = el.get("tags") or {}
        if not isinstance(tags, dict):
            continue
        hours = tags.get("opening_hours")
        if not isinstance(hours, str) or not hours.strip():
            continue
        center = _element_center(el)
        dist = _haversine_m(lat, lon, center[0], center[1]) if center else 99999.0
        el_name = _normalize_name(str(tags.get("name") or ""))
        name_bonus = 0.0
        if needle and el_name:
            if needle == el_name or needle in el_name or el_name in needle:
                name_bonus = -1000.0
        scored.append((dist + name_bonus, el))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0])
    return scored[0][1]


def build_overpass_query(lat: float, lon: float, radius_m: int = 80) -> str:
    return f"""
[out:json][timeout:25];
(
  node(around:{radius_m},{lat},{lon})["opening_hours"];
  way(around:{radius_m},{lat},{lon})["opening_hours"];
  relation(around:{radius_m},{lat},{lon})["opening_hours"];
);
out tags center;
""".strip()


def build_overpass_batch_query(
    points: list[tuple[float, float]],
    radius_m: int = 80,
) -> str:
    """Union around() queries for many lat/lon points into one Overpass request."""
    parts: list[str] = []
    for lat, lon in points:
        parts.append(f'  node(around:{radius_m},{lat},{lon})["opening_hours"];')
        parts.append(f'  way(around:{radius_m},{lat},{lon})["opening_hours"];')
        parts.append(f'  relation(around:{radius_m},{lat},{lon})["opening_hours"];')
    body = "\n".join(parts) if parts else "  node(around:1,0,0)[\"opening_hours\"];"
    return f"""
[out:json][timeout:25];
(
{body}
);
out tags center;
""".strip()


def _http_post_overpass(query: str, timeout: int = 30) -> dict[str, Any]:
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    request = urllib.request.Request(
        OVERPASS_URL,
        data=data,
        method="POST",
        headers={
            "User-Agent": OVERPASS_USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _load_fixture_payload() -> dict[str, Any]:
    if not OVERPASS_FIXTURE.exists():
        return {"elements": []}
    return json.loads(OVERPASS_FIXTURE.read_text(encoding="utf-8"))


def overpass_mode() -> str:
    """OVERPASS_MODE if set; else live when VERIFY_MODE=live, fixture otherwise."""
    explicit = os.getenv("OVERPASS_MODE")
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip().lower()
    verify = (os.getenv("VERIFY_MODE", "fixture") or "fixture").strip().lower()
    return "live" if verify == "live" else "fixture"


def fetch_overpass_elements(
    lat: float,
    lon: float,
    *,
    radius_m: int = 80,
    payload: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return (elements, meta). Uses overpass_mode() (fixture-safe by default)."""
    mode = overpass_mode()
    if payload is not None:
        elements = [e for e in (payload.get("elements") or []) if isinstance(e, dict)]
        return elements, {
            "mode": "injected",
            "is_fixture": True,
            "source": "injected_payload",
            "attribution": OSM_ATTRIBUTION,
        }

    if mode != "live":
        fixture = _load_fixture_payload()
        elements = [e for e in (fixture.get("elements") or []) if isinstance(e, dict)]
        # Keep only nearby fixture POIs (~1.5 km) so unrelated Boston samples do not match.
        filtered: list[dict[str, Any]] = []
        for el in elements:
            center = _element_center(el)
            if not center:
                continue
            if _haversine_m(lat, lon, center[0], center[1]) <= 1500:
                filtered.append(el)
        return filtered, {
            "mode": "fixture",
            "is_fixture": True,
            "source": str(OVERPASS_FIXTURE),
            "attribution": OSM_ATTRIBUTION,
            "note": "Using offline Overpass fixture. Set OVERPASS_MODE=live for real OSM queries.",
        }

    try:
        query = build_overpass_query(lat, lon, radius_m=radius_m)
        raw = _http_post_overpass(query)
        elements = [e for e in (raw.get("elements") or []) if isinstance(e, dict)]
        return elements, {
            "mode": "live",
            "is_fixture": False,
            "source": OVERPASS_URL,
            "attribution": OSM_ATTRIBUTION,
            "query_radius_m": radius_m,
        }
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError, KeyError) as exc:
        fixture = _load_fixture_payload()
        elements = [e for e in (fixture.get("elements") or []) if isinstance(e, dict)]
        return elements, {
            "mode": "fixture_fallback",
            "is_fixture": True,
            "source": str(OVERPASS_FIXTURE),
            "attribution": OSM_ATTRIBUTION,
            "error": str(exc),
            "note": f"Live Overpass failed ({exc}); using fixture if nearby.",
        }


def _empty_hours_result() -> dict[str, Any]:
    return {
        "source_url": "https://www.openstreetmap.org/copyright",
        "retrieved_at": None,
        "hours_verified": False,
        "date_specific_confirmed": False,
        "dates": {},
        "status": "unknown",
        "website": None,
        "opening_hours_raw": None,
        "osm_attribution": OSM_ATTRIBUTION,
        "mode": None,
        "is_fixture": None,
    }


def _apply_meta(result: dict[str, Any], meta: dict[str, Any]) -> None:
    result["mode"] = meta.get("mode")
    result["is_fixture"] = meta.get("is_fixture")
    result["source"] = meta.get("source")
    if meta.get("error"):
        result["error"] = meta["error"]
    if meta.get("note"):
        result["note"] = meta["note"]


def _finalize_hours_from_best(
    result: dict[str, Any],
    best: dict[str, Any] | None,
    *,
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    result["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    if not best:
        result["status"] = "no_match"
        return result

    tags = best.get("tags") or {}
    rule = str(tags.get("opening_hours") or "").strip()
    website = tags.get("website") or tags.get("contact:website")
    if isinstance(website, str) and website.strip():
        result["website"] = website.strip()
    result["opening_hours_raw"] = rule
    osm_type = best.get("type")
    osm_id = best.get("id")
    if osm_type and osm_id is not None:
        result["source_url"] = f"https://www.openstreetmap.org/{osm_type}/{osm_id}"
        result["osm_id"] = f"{osm_type}/{osm_id}"

    evaluated = evaluate_opening_hours_window(rule, start_date, end_date)
    result.update(
        {
            "hours_verified": evaluated["hours_verified"],
            "date_specific_confirmed": evaluated.get("date_specific_confirmed", False),
            "dates": evaluated.get("dates") or {},
            "status": evaluated.get("status") or "unknown",
            "parse_ok": evaluated.get("parse_ok"),
        }
    )
    if not evaluated.get("parse_ok"):
        result["status"] = "unparsed_opening_hours"
        result["hours_verified"] = False
    return result


def fetch_overpass_elements_batch(
    points: list[tuple[float, float]],
    *,
    radius_m: int = 80,
    payload: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Fetch opening_hours elements for many points in one Overpass round-trip when live.

    Fixture / injected payloads reuse the shared element list (matched per-place later).
    """
    mode = overpass_mode()
    if payload is not None:
        elements = [e for e in (payload.get("elements") or []) if isinstance(e, dict)]
        return elements, {
            "mode": "injected",
            "is_fixture": True,
            "source": "injected_payload",
            "attribution": OSM_ATTRIBUTION,
            "point_count": len(points),
        }

    if mode != "live":
        fixture = _load_fixture_payload()
        elements = [e for e in (fixture.get("elements") or []) if isinstance(e, dict)]
        return elements, {
            "mode": "fixture",
            "is_fixture": True,
            "source": str(OVERPASS_FIXTURE),
            "attribution": OSM_ATTRIBUTION,
            "point_count": len(points),
            "note": "Using offline Overpass fixture. Set OVERPASS_MODE=live for real OSM queries.",
        }

    if not points:
        return [], {
            "mode": "live",
            "is_fixture": False,
            "source": OVERPASS_URL,
            "attribution": OSM_ATTRIBUTION,
            "point_count": 0,
            "query_radius_m": radius_m,
        }

    try:
        query = build_overpass_batch_query(points, radius_m=radius_m)
        raw = _http_post_overpass(query)
        elements = [e for e in (raw.get("elements") or []) if isinstance(e, dict)]
        return elements, {
            "mode": "live",
            "is_fixture": False,
            "source": OVERPASS_URL,
            "attribution": OSM_ATTRIBUTION,
            "point_count": len(points),
            "query_radius_m": radius_m,
        }
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError, KeyError) as exc:
        fixture = _load_fixture_payload()
        elements = [e for e in (fixture.get("elements") or []) if isinstance(e, dict)]
        return elements, {
            "mode": "fixture_fallback",
            "is_fixture": True,
            "source": str(OVERPASS_FIXTURE),
            "attribution": OSM_ATTRIBUTION,
            "point_count": len(points),
            "error": str(exc),
            "note": f"Live Overpass batch failed ({exc}); using fixture if nearby.",
        }


def lookup_opening_hours(
    lat: float | None,
    lon: float | None,
    *,
    name: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    radius_m: int = 80,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Look up OSM opening_hours near a point and map onto the trip window."""
    result = _empty_hours_result()
    if lat is None or lon is None:
        result["status"] = "missing_coordinates"
        return result
    if not start_date or not end_date:
        result["status"] = "missing_dates"
        return result

    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        result["status"] = "invalid_coordinates"
        return result

    elements, meta = fetch_overpass_elements(
        lat_f, lon_f, radius_m=radius_m, payload=payload
    )
    _apply_meta(result, meta)
    best = select_best_overpass_element(elements, lat=lat_f, lon=lon_f, name=name)
    return _finalize_hours_from_best(
        result, best, start_date=start_date, end_date=end_date
    )


def lookup_opening_hours_batch(
    places: list[dict[str, Any]],
    *,
    start_date: str | None,
    end_date: str | None,
    radius_m: int = 80,
    payload: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Resolve opening hours for many places with at most one Overpass HTTP call when live.

    Returns (per-place hours results aligned with input order, batch meta).
    """
    if not start_date or not end_date:
        results = [_empty_hours_result() for _ in places]
        for result in results:
            result["status"] = "missing_dates"
        return results, {"point_count": 0, "mode": None}

    points: list[tuple[float, float]] = []
    point_indexes: list[int] = []
    for idx, place in enumerate(places):
        try:
            lat_f = float(place.get("lat"))
            lon_f = float(place.get("lon"))
        except (TypeError, ValueError):
            continue
        points.append((lat_f, lon_f))
        point_indexes.append(idx)

    elements, meta = fetch_overpass_elements_batch(
        points, radius_m=radius_m, payload=payload
    )

    results: list[dict[str, Any]] = []
    for idx, place in enumerate(places):
        result = _empty_hours_result()
        _apply_meta(result, meta)
        if place.get("lat") is None or place.get("lon") is None:
            result["status"] = "missing_coordinates"
            results.append(result)
            continue
        try:
            lat_f = float(place.get("lat"))
            lon_f = float(place.get("lon"))
        except (TypeError, ValueError):
            result["status"] = "invalid_coordinates"
            results.append(result)
            continue

        # Batch responses union nearby POIs for every point — restrict candidates
        # to this place's neighborhood so hours are not assigned across the city.
        max_match_m = 1500.0 if meta.get("mode") in {"fixture", "fixture_fallback"} else float(
            max(radius_m * 3, 250)
        )
        candidate_elements = []
        for el in elements:
            center = _element_center(el)
            if not center:
                continue
            if _haversine_m(lat_f, lon_f, center[0], center[1]) <= max_match_m:
                candidate_elements.append(el)

        best = select_best_overpass_element(
            candidate_elements,
            lat=lat_f,
            lon=lon_f,
            name=str(place.get("name") or "") or None,
        )
        results.append(
            _finalize_hours_from_best(
                result, best, start_date=start_date, end_date=end_date
            )
        )

    meta_out = dict(meta)
    meta_out["resolved_points"] = len(point_indexes)
    return results, meta_out


def polite_pause(seconds: float | None = None) -> None:
    delay = seconds
    if delay is None:
        try:
            delay = float(os.getenv("VERIFY_SLEEP_SEC", "0.4"))
        except ValueError:
            delay = 0.4
    if delay and delay > 0:
        time.sleep(delay)
