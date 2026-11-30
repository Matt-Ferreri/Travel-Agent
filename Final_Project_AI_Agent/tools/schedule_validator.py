
"""Validate proposed daily travel schedules."""

from datetime import datetime, timedelta


def validate_schedule(activities):
    """Check visit times, opening hours, and activity conflicts."""

    conflicts = []
    warnings = []
    checked = []

    for activity in activities:
        name = activity.get("name", "Unknown attraction")
        date = activity.get("date")
        start = activity.get("start_time")
        end = activity.get("end_time")

        if not all([date, start, end]):
            conflicts.append(
                f"{name}: missing date or visit time"
            )
            continue

        try:
            start_dt = datetime.fromisoformat(
                f"{date}T{start}"
            )
            end_dt = datetime.fromisoformat(
                f"{date}T{end}"
            )
        except ValueError:
            conflicts.append(
                f"{name}: invalid date or time format"
            )
            continue

        if end_dt <= start_dt:
            conflicts.append(
                f"{name}: visit end must be after start"
            )
            continue

        # Check official schedule status before comparing time windows.
        official_status = activity.get("official_schedule_status")
        date_confirmed = activity.get("date_specific_confirmed")

        if official_status == "scheduled_closed":
            conflicts.append(
                f"{name}: attraction is scheduled closed"
            )
        elif official_status == "scheduled_open" and date_confirmed is not True:
            warnings.append(
                f"{name}: regular hours published, "
                "but date-specific opening is not confirmed"
            )

        opening = activity.get("opening_time")
        closing = activity.get("closing_time")

        if opening and closing:
            try:
                opening_dt = datetime.fromisoformat(
                    f"{date}T{opening}"
                )
                closing_dt = datetime.fromisoformat(
                    f"{date}T{closing}"
                )

                if start_dt < opening_dt or end_dt > closing_dt:
                    conflicts.append(
                        f"{name}: visit falls outside opening hours"
                    )
            except ValueError:
                warnings.append(
                    f"{name}: opening hours could not be parsed"
                )
        else:
            warnings.append(
                f"{name}: opening hours unknown"
            )

        checked.append({
            "name": name,
            "date": date,
            "start": start_dt,
            "end": end_dt,
        })

    # Check for overlapping activities.
    checked.sort(key=lambda item: item["start"])

    for previous, current in zip(checked, checked[1:]):
        if current["start"] < previous["end"]:
            conflicts.append(
                f"{previous['name']} overlaps with "
                f"{current['name']}"
            )

    if conflicts:
        status = "conflicts_found"
    elif warnings:
        status = "needs_verification"
    else:
        status = "valid"

    return {
        "status": status,
        "activities_checked": len(checked),
        "conflicts": conflicts,
        "warnings": warnings,
        "schedule_valid": status == "valid",
    }


def parse_published_hours(hours_text):
    """Convert published 12-hour opening windows to HH:MM.

    Returns None for closed, missing, or unsupported formats.
    """
    import re
    from datetime import datetime

    if not isinstance(hours_text, str):
        return None

    text = hours_text.strip().lower()

    if text == "closed":
        return None

    pattern = (
        r"^([0-9]{1,2}(?::[0-9]{2})?\s*[ap]m)"
        r"\s*[-–—]\s*"
        r"([0-9]{1,2}(?::[0-9]{2})?\s*[ap]m)$"
    )

    match = re.fullmatch(pattern, text)

    if not match:
        return None

    def convert(value):
        value = re.sub(r"\s+", "", value)
        fmt = "%I:%M%p" if ":" in value else "%I%p"
        return datetime.strptime(value, fmt).strftime("%H:%M")

    return {
        "opening_time": convert(match.group(1)),
        "closing_time": convert(match.group(2)),
    }
