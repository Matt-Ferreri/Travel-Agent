"""Attraction verification metadata and date-specific status."""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlparse


def normalize_source_url(value):
    if not isinstance(value, str):
        return None

    value = value.strip()
    match = re.fullmatch(r"\[[^\]]+\]\((https?://[^)]+)\)", value)

    if match:
        return match.group(1)

    if value.startswith(("https://", "http://")):
        return value

    return None


def annotate_attraction(place, start_date=None, end_date=None, mode="fixture"):
    """Attach verification metadata without claiming unverified facts."""

    place = dict(place)

    # Time when our verification process examined the record
    checked_at = datetime.now(timezone.utc).isoformat()

    # Validate requested dates if provided
    if start_date:
        date.fromisoformat(start_date)
    if end_date:
        date.fromisoformat(end_date)
    if start_date and end_date and start_date > end_date:
        raise ValueError("start_date must not be after end_date")

    is_operating = place.get("is_operating", True)
    is_historical = bool(place.get("is_historical"))
    if is_historical or is_operating is False:
        operating_status = "closed_or_historical"
        verification_status = "not_operating"
        open_on_dates = "closed"
    else:
        operating_status = "assumed_operating"
        verification_status = "unverified"
        open_on_dates = "unknown"

    place["verification"] = {
        "checked_at": checked_at,
        "data_source": "OpenTripMap" if mode == "live" else "fixture",
        "source_url": normalize_source_url(place.get("source_url")),
        "live_data_retrieved": mode == "live",
        "hours_verified": False,
        "price_verified": False,
        "operating_status": operating_status,
        "requested_start_date": start_date,
        "requested_end_date": end_date,
        "open_on_requested_dates": open_on_dates,
        "verification_status": verification_status,
    }

    return place


def is_wikipedia_or_wikidata_url(url: str | None) -> bool:
    if not url:
        return True
    host = (urlparse(url).netloc or "").lower()
    return (
        "wikipedia.org" in host
        or "wikidata.org" in host
        or "wikimedia.org" in host
    )


def is_official_candidate_url(url: str | None) -> bool:
    normalized = normalize_source_url(url)
    if not normalized:
        return False
    if is_wikipedia_or_wikidata_url(normalized):
        return False
    host = (urlparse(normalized).netloc or "").lower()
    if not host or host in {"opentripmap.com", "www.opentripmap.com"}:
        return False
    return True


def resolve_official_url(
    place: dict[str, Any],
    overpass_website: str | None = None,
) -> str | None:
    """Prefer non-Wikipedia official URLs from place metadata or Overpass website tags."""
    candidates = [
        overpass_website,
        place.get("website"),
        place.get("official_url"),
        place.get("source_url"),
        (place.get("verification") or {}).get("source_url"),
    ]
    for raw in candidates:
        url = normalize_source_url(raw)
        if is_official_candidate_url(url):
            return url
    return None


def verify_mfa_hours(start_date, end_date):
    """Check MFA's published regular hours for requested dates."""
    import requests
    from bs4 import BeautifulSoup
    from datetime import timedelta

    url = "https://www.mfa.org/visit"

    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)

    if end < start:
        raise ValueError("End date cannot precede start date")

    result = {
        "source_url": url,
        "retrieved_at": None,
        "hours_verified": False,
        "date_specific_confirmed": False,
        "dates": {},
        "status": "unknown",
    }

    try:
        response = requests.get(url, timeout=15)
        response.raise_for_status()

        result["retrieved_at"] = datetime.now(timezone.utc).isoformat()

        soup = BeautifulSoup(response.text, "html.parser")
        for element in soup(["script", "style", "nav", "footer"]):
            element.decompose()

        lines = [
            line.strip()
            for line in soup.get_text("\n", strip=True).splitlines()
            if line.strip()
        ]

        weekdays = [
            "Monday", "Tuesday", "Wednesday", "Thursday",
            "Friday", "Saturday", "Sunday"
        ]

        # Limit extraction to the Hours section.
        hours_start = next(
            i for i, line in enumerate(lines)
            if line == "Hours"
        )
        admission_start = next(
            i for i in range(hours_start + 1, len(lines))
            if lines[i] == "Admission"
        )

        section = lines[hours_start + 1:admission_start]

        weekly_hours = {}

        for i, line in enumerate(section[:-1]):
            if line in weekdays:
                value = section[i + 1]
                if value == "Closed" or (
                    ("am" in value.lower() or "pm" in value.lower())
                    and ("–" in value or "-" in value)
                ):
                    weekly_hours[line] = value

        if len(weekly_hours) != 7:
            return result

        result["hours_verified"] = True

        current = start
        while current <= end:
            day = current.strftime("%A")
            published_hours = weekly_hours[day]

            result["dates"][current.isoformat()] = {
                "weekday": day,
                "hours": published_hours,
                "status": (
                    "scheduled_closed"
                    if published_hours == "Closed"
                    else "scheduled_open"
                ),
            }

            current += timedelta(days=1)

        result["status"] = "regular_schedule_checked"

    except (requests.RequestException, ValueError, StopIteration, IndexError):
        pass

    return result


def verify_mfa_prices():
    """Retrieve MFA general admission prices from its official website."""
    import requests
    from bs4 import BeautifulSoup

    url = "https://www.mfa.org/visit"

    result = {
        "source_url": url,
        "retrieved_at": None,
        "price_verified": False,
        "ticket_type": "General Admission",
        "prices_usd": {},
        "status": "unknown",
    }

    try:
        response = requests.get(url, timeout=15)
        response.raise_for_status()

        result["retrieved_at"] = datetime.now(timezone.utc).isoformat()

        soup = BeautifulSoup(response.text, "html.parser")

        for element in soup(["script", "style", "nav", "footer"]):
            element.decompose()

        lines = [
            line.strip()
            for line in soup.get_text("\n", strip=True).splitlines()
            if line.strip()
        ]

        admission_start = lines.index("Admission")
        section = lines[admission_start:]

        expected_headers = [
            "Members",
            "Adults",
            "Youths 7–17",
            "Youths 0–6",
        ]

        general_index = section.index("General Admission")

        if section[1:5] != expected_headers:
            return result

        raw_prices = section[general_index + 1:general_index + 5]

        if len(raw_prices) != 4:
            return result

        def parse_price(value):
            if value == "Free":
                return 0
            if value.startswith("$") and value[1:].isdigit():
                return int(value[1:])
            raise ValueError("Unrecognized price format")

        parsed = [parse_price(value) for value in raw_prices]

        result["prices_usd"] = {
            "members": parsed[0],
            "adults": parsed[1],
            "youths_7_17": parsed[2],
            "youths_0_6": parsed[3],
        }

        result["price_verified"] = True
        result["status"] = "general_admission_prices_checked"

    except (
        requests.RequestException,
        ValueError,
        IndexError,
    ):
        pass

    return result


def _html_to_lines(html: str) -> list[str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["script", "style", "nav", "footer"]):
        element.decompose()
    return [
        line.strip()
        for line in soup.get_text("\n", strip=True).splitlines()
        if line.strip()
    ]


_PRICE_RE = re.compile(
    r"(?P<label>adults?|general\s+admission|admission|tickets?|seniors?|children?|kids?|youths?)"
    r"[^\n$]{0,40}\$(?P<amount>\d{1,3}(?:\.\d{2})?)",
    re.IGNORECASE,
)
_PRICE_RE_FLIP = re.compile(
    r"\$(?P<amount>\d{1,3}(?:\.\d{2})?)\s*(?:[-–—]\s*)?"
    r"(?P<label>adults?|general\s+admission|admission|seniors?|children?|kids?|youths?)",
    re.IGNORECASE,
)


def parse_generic_admission_prices(html: str) -> dict[str, Any] | None:
    """
    Best-effort parse of adult general admission from page text.
    Returns None when no confident adult/GA price is found.
    """
    lines = _html_to_lines(html)
    text = "\n".join(lines)
    # Prefer an Admission / Tickets section when present.
    lowered = [line.lower() for line in lines]
    start_idx = 0
    for marker in ("admission", "tickets", "ticket prices", "pricing"):
        if marker in lowered:
            start_idx = lowered.index(marker)
            break
    section = "\n".join(lines[start_idx : start_idx + 80])

    adults: list[float] = []
    children: list[float] = []
    for pattern in (_PRICE_RE, _PRICE_RE_FLIP):
        for match in pattern.finditer(section):
            label = match.group("label").lower()
            amount = float(match.group("amount"))
            if "child" in label or "kid" in label or "youth" in label:
                children.append(amount)
            elif "adult" in label or "general" in label or label in {"admission", "ticket", "tickets"}:
                adults.append(amount)

    if not adults:
        # Free admission cue near admission section.
        if re.search(r"\bfree\s+(general\s+)?admission\b", section, re.IGNORECASE):
            return {
                "prices_usd": {"adults": 0},
                "ticket_type": "General Admission",
                "status": "general_admission_prices_checked",
            }
        return None

    # Prefer the most common / first adult price in the section.
    adult_price = adults[0]
    prices: dict[str, float] = {"adults": adult_price}
    if children:
        prices["children"] = children[0]
    return {
        "prices_usd": prices,
        "ticket_type": "General Admission",
        "status": "general_admission_prices_checked",
    }


def verify_official_prices(url: str, html: str | None = None) -> dict[str, Any]:
    """Fetch (or accept) an official page and extract admission prices when confident."""
    import requests

    result: dict[str, Any] = {
        "source_url": url,
        "retrieved_at": None,
        "price_verified": False,
        "ticket_type": "General Admission",
        "prices_usd": {},
        "status": "unknown",
    }
    if not is_official_candidate_url(url):
        result["status"] = "skipped_non_official_url"
        return result

    try:
        if html is None:
            response = requests.get(
                url,
                timeout=20,
                headers={"User-Agent": "TravelAgent-M2/1.0 (course project)"},
            )
            response.raise_for_status()
            html = response.text
        result["retrieved_at"] = datetime.now(timezone.utc).isoformat()
        parsed = parse_generic_admission_prices(html)
        if not parsed:
            result["status"] = "parse_failed"
            return result
        result["prices_usd"] = parsed["prices_usd"]
        result["ticket_type"] = parsed.get("ticket_type", "General Admission")
        result["price_verified"] = True
        result["status"] = parsed.get("status", "general_admission_prices_checked")
    except (requests.RequestException, ValueError, TypeError):
        result["status"] = "fetch_failed"
    return result


def _apply_hours_check(place: dict[str, Any], hours_check: dict[str, Any]) -> None:
    verification = place.setdefault("verification", {})
    verification["official_hours_check"] = hours_check
    verification["hours_verified"] = bool(hours_check.get("hours_verified"))
    if hours_check.get("source_url"):
        verification["official_hours_source"] = hours_check["source_url"]
    if not hours_check.get("hours_verified"):
        return

    statuses = [item.get("status") for item in (hours_check.get("dates") or {}).values()]
    if statuses and all(status == "scheduled_open" for status in statuses):
        schedule_status = "scheduled_open"
    elif "scheduled_closed" in statuses:
        schedule_status = "scheduled_closed"
    else:
        schedule_status = "unknown"
    verification["open_on_requested_dates"] = schedule_status
    _refresh_verification_status(verification)


def _apply_price_check(place: dict[str, Any], price_check: dict[str, Any]) -> None:
    verification = place.setdefault("verification", {})
    verification["official_price_check"] = price_check
    verification["price_verified"] = bool(price_check.get("price_verified"))
    if price_check.get("source_url"):
        verification["official_price_source"] = price_check["source_url"]
    if price_check.get("price_verified"):
        prices = price_check.get("prices_usd") or {}
        if "adults" in prices:
            place["estimated_cost_usd"] = prices["adults"]
        if "children" in prices or "youths_0_6" in prices or "youths_7_17" in prices:
            child = prices.get("children")
            if child is None:
                child = prices.get("youths_7_17", prices.get("youths_0_6"))
            if child is not None:
                place["child_cost_usd"] = child
    _refresh_verification_status(verification)


def _refresh_verification_status(verification: dict[str, Any]) -> None:
    if verification.get("operating_status") == "closed_or_historical":
        verification["verification_status"] = "not_operating"
        return
    hours_ok = bool(verification.get("hours_verified"))
    price_ok = bool(verification.get("price_verified"))
    if hours_ok and price_ok:
        verification["verification_status"] = "hours_and_price_verified"
    elif hours_ok:
        verification["verification_status"] = "hours_only_verified"
    elif price_ok:
        verification["verification_status"] = "price_only_verified"
    else:
        verification["verification_status"] = "unverified"


def _is_mfa(place: dict[str, Any]) -> bool:
    name = str(place.get("name") or "").lower()
    return "museum of fine arts" in name


def verify_mode() -> str:
    return (os.getenv("VERIFY_MODE", "fixture") or "fixture").strip().lower()


def max_price_checks() -> int:
    """Cap live official-site price scrapes (default 3)."""
    try:
        return max(0, int(os.getenv("VERIFY_MAX_PRICE_CHECKS", "3")))
    except ValueError:
        return 3


def _skipped_price_check(status: str, source_url: str | None = None) -> dict[str, Any]:
    return {
        "source_url": source_url,
        "retrieved_at": None,
        "price_verified": False,
        "ticket_type": "General Admission",
        "prices_usd": {},
        "status": status,
    }


def enrich_place_hours_prices(
    place: dict[str, Any],
    *,
    start_date: str | None,
    end_date: str | None,
    overpass_payload: dict[str, Any] | None = None,
    price_html: str | None = None,
    skip_network_pause: bool = False,
    hours_check: dict[str, Any] | None = None,
    allow_price_fetch: bool = True,
) -> dict[str, Any]:
    """
    Enrich one place with Overpass hours + official-site prices when VERIFY_MODE=live.

    Soft-fails: never invents hours/prices on miss.
    When hours_check is provided, Overpass lookup is skipped (used by batch enrich_places).
    When allow_price_fetch is False, network price scrapes are skipped (price shortlist cap).
    """
    place = dict(place)
    if "verification" not in place:
        place = annotate_attraction(place, start_date=start_date, end_date=end_date)

    verification = place["verification"]
    if verification.get("operating_status") == "closed_or_historical":
        return place

    mode = verify_mode()
    verification["verify_mode"] = mode
    if mode != "live":
        verification["enrichment"] = "skipped_fixture_mode"
        return place
    if not start_date or not end_date:
        verification["enrichment"] = "skipped_missing_dates"
        return place

    from tools.overpass_hours import lookup_opening_hours, overpass_mode, polite_pause

    # 1) Hours via Overpass (precomputed batch result, injected payload, or single lookup).
    if hours_check is None:
        hours_check = lookup_opening_hours(
            place.get("lat"),
            place.get("lon"),
            name=str(place.get("name") or "") or None,
            start_date=start_date,
            end_date=end_date,
            payload=overpass_payload,
        )
        if (
            not skip_network_pause
            and overpass_mode() == "live"
            and overpass_payload is None
        ):
            polite_pause()

    # MFA official hours as fallback when Overpass missed and network is allowed.
    if (
        not hours_check.get("hours_verified")
        and _is_mfa(place)
        and overpass_payload is None
        and overpass_mode() == "live"
        and price_html is None
    ):
        hours_check = verify_mfa_hours(start_date, end_date)
        if not skip_network_pause:
            polite_pause()

    overpass_website = hours_check.get("website")
    _apply_hours_check(place, hours_check)

    # 2) Prices: MFA dedicated parser, else generic official-site scrape (optional shortlist).
    price_check: dict[str, Any]
    if _is_mfa(place) and price_html is None and overpass_mode() == "live":
        if not allow_price_fetch:
            price_check = _skipped_price_check(
                "skipped_price_cap", source_url="https://www.mfa.org/visit"
            )
        else:
            price_check = verify_mfa_prices()
            if not skip_network_pause:
                polite_pause()
    else:
        official_url = resolve_official_url(place, overpass_website=overpass_website)
        if not official_url:
            price_check = _skipped_price_check("no_official_url")
        elif not allow_price_fetch and price_html is None:
            price_check = _skipped_price_check(
                "skipped_price_cap", source_url=official_url
            )
        else:
            price_check = verify_official_prices(official_url, html=price_html)
            if not skip_network_pause and price_html is None:
                polite_pause()

    _apply_price_check(place, price_check)
    verification["enrichment"] = "live"
    return place


def enrich_places(
    places: list[dict[str, Any]],
    *,
    start_date: str | None,
    end_date: str | None,
    overpass_payload: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Enrich places with batched Overpass hours + shortlisted price scrapes.

    Hours: one Overpass round-trip for the whole list when live (unless payload injected).
    Prices: at most VERIFY_MAX_PRICE_CHECKS network scrapes (default 3).
    """
    from tools.overpass_hours import (
        lookup_opening_hours_batch,
        overpass_mode,
        polite_pause,
    )

    mode = verify_mode()
    price_cap = max_price_checks()

    if mode != "live" or not start_date or not end_date:
        enriched: list[dict[str, Any]] = []
        for place in places:
            item = enrich_place_hours_prices(
                place,
                start_date=start_date,
                end_date=end_date,
                overpass_payload=overpass_payload,
                skip_network_pause=True,
            )
            enriched.append(item)
        return enriched, {
            "verify_mode": mode,
            "count": len(enriched),
            "hours_ok": 0,
            "prices_ok": 0,
            "price_checks_attempted": 0,
            "price_check_cap": price_cap,
            "overpass_batch": False,
        }

    hours_list, batch_meta = lookup_opening_hours_batch(
        places,
        start_date=start_date,
        end_date=end_date,
        payload=overpass_payload,
    )
    used_live_batch = (
        overpass_payload is None
        and batch_meta.get("mode") == "live"
        and int(batch_meta.get("resolved_points") or 0) > 0
    )
    if used_live_batch:
        polite_pause()

    enriched = []
    hours_ok = 0
    prices_ok = 0
    price_checks_attempted = 0

    for place, hours_check in zip(places, hours_list):
        preview = dict(place)
        if "verification" not in preview:
            preview = annotate_attraction(
                preview, start_date=start_date, end_date=end_date
            )
        closed = (preview.get("verification") or {}).get(
            "operating_status"
        ) == "closed_or_historical"

        would_fetch_price = False
        if not closed:
            if _is_mfa(place) and overpass_mode() == "live" and overpass_payload is None:
                would_fetch_price = True
            elif resolve_official_url(
                place, overpass_website=hours_check.get("website")
            ):
                would_fetch_price = True

        allow_price = False
        if would_fetch_price and price_checks_attempted < price_cap:
            allow_price = True
            price_checks_attempted += 1

        item = enrich_place_hours_prices(
            place,
            start_date=start_date,
            end_date=end_date,
            overpass_payload=overpass_payload,
            hours_check=hours_check,
            allow_price_fetch=allow_price,
            skip_network_pause=False,
        )
        verification = item.get("verification") or {}
        if verification.get("hours_verified"):
            hours_ok += 1
        if verification.get("price_verified"):
            prices_ok += 1
        enriched.append(item)

    summary = {
        "verify_mode": mode,
        "count": len(enriched),
        "hours_ok": hours_ok,
        "prices_ok": prices_ok,
        "price_checks_attempted": price_checks_attempted,
        "price_check_cap": price_cap,
        "overpass_batch": True,
        "overpass_mode": batch_meta.get("mode"),
    }
    return enriched, summary
