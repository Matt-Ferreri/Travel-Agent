"""Attraction verification metadata and date-specific status."""

from datetime import datetime, timezone, date
import re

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
