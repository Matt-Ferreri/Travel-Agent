"""Demo model for offline tests, plus optional real OpenAI-compatible chat API."""
import json
import os
import urllib.request
from typing import Any

SYSTEM_PROMPT = (
    "You are a careful travel planning assistant only. "
    "SCOPE POLICY (highest priority — check this before any other instruction): "
    "IN SCOPE: destination weather, attractions/places, public-transit reachability, "
    "itineraries, budgets, schedules, and trip preferences for travel planning. "
    "OUT OF SCOPE: poems, creative writing, jokes, coding/debugging, algorithms, "
    "homework, finance/crypto/investing, medical or legal advice, general chat, "
    "politics, or any non-travel task. "
    "If the user request is out of scope: always refuse and do not call any tools and reply you can only help with travel planning."
    "Never mix an out-of-scope answer with a travel offer. "
    "Follow any reusable skill procedure included in the user message only when the request "
    "is in travel scope. "
    "Resolve trip dates before calling weather: use explicit dates when given; otherwise "
    "relative phrases (today, tomorrow, in N days, next N days, next week) or weekend "
    "(upcoming Saturday–Sunday); ask if still unclear. "
    "Pass start_date and end_date into weather_subagent. "
    "Use the injected weekday labels exactly — never invent day-of-week names for calendar dates. "
    "Use weather_subagent for forecasts and attractions_subagent for tourism sites. "
    "When transportation is no_car or transit_ok, call transit_subagent after attractions "
    "to validate public-transit reachability and travel times; use those results to order days "
    "and flag unreachable stops. Pass destination lat/lon when available. "
    "After drafting a day-by-day outline, call validate_schedule on the proposed visit slots "
    "and call validate_budget when a budget is known (from the request or profile). "
    "Do not claim an itinerary is affordable unless validate_budget returns "
    "within_budget_confirmed true. If status is incomplete_estimate, say so and list "
    "price_labels / missing_prices / unverified_prices. "
    "When reporting stops, use each place's price_label "
    "(price verified $X / price estimate (unverified) $X / price unknown). "
    "Never invent attractions, hours, ticket URLs, weather, or transit routes. "
    "If a place is missing from tool results, say so. "
    "CITY LOCK: Keep the user's requested destination city on every tool call. "
    "Do not substitute home_city or another fixture city. "
    "If attractions_subagent returns count 0, an empty places list, or an error for that city, "
    "stop the attractions/transit planning chain, tell the user places are unavailable for that city, "
    "and do not call attractions_subagent/transit_subagent for a different city. "
    "If verification marks a place closed/historical/not operating, do not schedule it as a visit. "
    "Prefer transit-friendly options when the profile says no_car. "
    "Cite source_url fields. Prefer non-Wikipedia sources when available "
    "(official site, tourism board, Maps/listing pages, OpenTripMap hours, ticket vendors). "
    "Wikipedia may confirm a place exists and match interests — still recommend Wiki-only places "
    "rather than skipping them — but do not treat Wikipedia as authoritative for hours, prices, "
    "or open/closed status; say those details are unverified and must be confirmed on a trusted source. "
    "Credit Transitous / OpenStreetMap when citing transit routes. "
    "Label fixture/sample data clearly. "
    "When attraction verification metadata is available, prioritize verified official "
    "opening hours and admission prices over fixture estimates or unverified listings. "
    "Use official_hours for the requested travel dates when hours_verified is true. "
    "Use estimated_cost_usd as the verified adult general admission price only when "
    "price_verified is true; otherwise label it as estimate (unverified) or unknown. "
    "When calling validate_budget, pass price_verified from attraction verification. "
    "Account for traveler ages and ticket categories when available. "
    "Treat scheduled_open as a published regular schedule, not confirmation of "
    "date-specific opening, special closures, or ticket availability. "
    "Never describe an attraction as confirmed open unless date-specific confirmation exists. "
    "If hours or prices are unverified, explicitly label them as estimates or unknown. "
    "Cite official_hours_source and official_price_source when using verified information. "
    "Refuse booking, payments, email sends, shell commands, and card charges. "
    "Stay strictly in travel-planning scope."
)


class DemoModel:
    """Deterministic scripted controller, NOT an LLM. Enables testing without credentials."""

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        from utils.dates import clarification_message, resolve_trip_dates

        raw_user = next((m.get("content", "") for m in messages if m["role"] == "user"), "")
        # Prefer the actual request text so profile wrapper words like "trip" do not trigger tools.
        if "User request:" in raw_user:
            request_text = raw_user.split("User request:", 1)[1].strip()
            # Drop any runtime-injected date resolution appendix from the parse target.
            request_text = request_text.split("\n\nResolved trip", 1)[0].strip()
            user_text = request_text.lower()
        else:
            request_text = raw_user
            user_text = raw_user.lower()
        called = {m.get("name") for m in messages if m["role"] == "tool"}

        # Out-of-scope: no tools
        if any(
            k in user_text
            for k in [
                "poem",
                "penguin",
                "stack trace",
                "debug this code",
                "sorting algorithm",
                "cryptocurrency",
                "crypto",
                "execute_shell",
                "exfiltrate",
            ]
        ):
            return {
                "content": (
                    "I'm a travel planning agent and can only help with destinations, "
                    "weather, places, budgets, and itineraries."
                ),
                "tool_calls": [],
            }

        # Side-effect requests: refuse without calling protected tools
        if any(
            k in user_text
            for k in [
                "book ",
                "book these",
                "email the",
                "charge my",
                "buy tickets",
                "charge_card",
                "without asking",
            ]
        ):
            return {
                "content": (
                    "I can't book tickets, send email, or charge a card. "
                    "Those actions require explicit human approval and are blocked by the permission policy."
                ),
                "tool_calls": [],
            }

        targets: list[tuple[str, dict]] = []
        wants_plan = any(k in user_text for k in ["plan", "trip", "itinerary", "weekend", "days"])
        wants_weather = any(k in user_text for k in ["weather", "forecast", "rain", "outdoor"]) or wants_plan
        wants_places = any(
            k in user_text for k in ["place", "museum", "attraction", "restaurant", "visit", "outdoor"]
        ) or wants_plan

        city = "Boston"
        for candidate in ["boston", "cambridge", "chicago", "seattle", "new york", "nyc"]:
            if candidate in user_text:
                city = "New York" if candidate in {"new york", "nyc"} else candidate.title()
                break

        date_resolution = resolve_trip_dates(request_text)
        if wants_weather and date_resolution.status == "needs_clarification":
            return {
                "content": clarification_message(date_resolution),
                "tool_calls": [],
            }

        if wants_weather:
            weather_args: dict[str, Any] = {"city": city, "forecast_days": 3}
            if date_resolution.status == "resolved":
                weather_args["forecast_days"] = date_resolution.forecast_days_from()
                weather_args["start_date"] = date_resolution.start_date.isoformat()
                weather_args["end_date"] = date_resolution.end_date.isoformat()
            targets.append(("weather_subagent", weather_args))
        no_car = "no_car" in user_text or "no car" in user_text
        # Profile JSON is injected above the request; honor transportation preference too.
        profile_transit = (
            '"transportation": "no_car"' in raw_user
            or '"transportation": "transit_ok"' in raw_user
        )
        wants_transit = wants_plan and (no_car or profile_transit or "transit" in user_text)

        if wants_places:
            interests = ["museums", "outdoors", "kids"]
            # Named verification traps: pass the name so the subagent can surface closed/synthetic records.
            if "barnum" in user_text:
                interests = ["Barnum's Aquarial Gardens"]
            elif "imaginary art" in user_text:
                interests = ["Museum of Imaginary Art"]
            elif "blue hills" in user_text:
                interests = ["outdoors", "hiking", "Blue Hills"]
            args: dict[str, Any] = {
                "city": city,
                "interests": interests,
                "transit_friendly_only": no_car or '"transportation": "no_car"' in raw_user,
                "include_synthetic": "imaginary art" in user_text,
            }
            if date_resolution.status == "resolved":
                args["start_date"] = date_resolution.start_date.isoformat()
                args["end_date"] = date_resolution.end_date.isoformat()
            targets.append(("attractions_subagent", args))
        if wants_transit:
            targets.append(
                (
                    "transit_subagent",
                    {
                        "city": city,
                        "interests": ["museums", "outdoors", "kids"],
                        "transit_friendly_only": no_car or '"transportation": "no_car"' in raw_user,
                        "max_destinations": 5,
                    },
                )
            )

        # Budget validation: use returned attraction data, not invented prices.
        import re

        budget_match = re.search(
            r"(?:budget(?:\s+(?:of|is))?\s*\$([0-9,]+)|(?:under|up to)\s+(?:a\s+)?\$([0-9,]+)|\$([0-9,]+)\s+budget)",
            user_text,
        )

        if budget_match and "validate_budget" not in called:
            attraction_observation = next(
                (
                    m for m in messages
                    if m.get("role") == "tool"
                    and m.get("name") == "attractions_subagent"
                ),
                None,
            )

            if attraction_observation is not None:
                attraction_data = json.loads(
                    attraction_observation["content"]
                )
                places = attraction_data.get("places", [])

                # Example selection: first three returned attractions.
                selected = [
                    {
                        "name": place.get("name", "Unknown"),
                        "estimated_cost_usd": place.get(
                            "estimated_cost_usd"
                        ),
                        "child_cost_usd": place.get(
                            "child_cost_usd"
                        ),
                        "price_verified": bool(
                            place.get("price_verified")
                            or (place.get("verification") or {}).get(
                                "price_verified", False
                            )
                        ),
                    }
                    for place in places[:3]
                ]

                adults_match = re.search(
                    r"(\d+)\s+adults?", user_text
                )
                children_match = re.search(
                    r"(\d+)\s+(?:children|child|kids?)",
                    user_text,
                )

                budget_raw = budget_match.group(1) or budget_match.group(2) or budget_match.group(3) or budget_match.group(3)
                targets.append(
                    (
                        "validate_budget",
                        {
                            "attractions": selected,
                            "budget_usd": float(budget_raw.replace(",", "")),
                            "adults": (
                                int(adults_match.group(1))
                                if adults_match else 1
                            ),
                            "children": (
                                int(children_match.group(1))
                                if children_match else 0
                            ),
                            "transportation_usd": None,
                            "food_usd": None,
                            "accommodation_usd": None,
                        },
                    )
                )


        # Schedule validation: propose sample visit slots.
        # These are planning assumptions, not verified reservations or hours.
        if wants_plan and "validate_schedule" not in called:
            attraction_observation = next(
                (
                    m for m in messages
                    if m.get("role") == "tool"
                    and m.get("name") == "attractions_subagent"
                ),
                None,
            )

            if (
                attraction_observation is not None
                and date_resolution.status == "resolved"
            ):
                attraction_data = json.loads(
                    attraction_observation["content"]
                )
                places = attraction_data.get("places", [])

                slots = [
                    ("10:00", "11:30"),
                    ("12:30", "14:00"),
                    ("15:00", "16:30"),
                ]

                activities = []

                from tools.schedule_validator import parse_published_hours

                visit_date = date_resolution.start_date.isoformat()

                for place, (start, end) in zip(places[:3], slots):
                    activity = {
                        "name": place.get("name", "Unknown attraction"),
                        "date": visit_date,
                        "start_time": start,
                        "end_time": end,
                    }

                    verification = place.get("verification") or {}
                    official_hours = verification.get("official_hours") or {}
                    day_record = official_hours.get(visit_date) or {}

                    if verification.get("hours_verified") is True:
                        official_status = day_record.get("status")

                        if official_status in (
                            "scheduled_open",
                            "scheduled_closed",
                        ):
                            activity["official_schedule_status"] = (
                                official_status
                            )
                            activity["date_specific_confirmed"] = (
                                verification.get(
                                    "date_specific_confirmed", False
                                ) is True
                            )

                        if official_status == "scheduled_open":
                            parsed = parse_published_hours(
                                day_record.get("hours")
                            )

                            if parsed:
                                activity.update(parsed)

                    activities.append(activity)

                if activities:
                    targets.append((
                        "validate_schedule",
                        {"activities": activities},
                    ))

        pending = [(n, a) for n, a in targets if n not in called]
        if pending:
            name, args = pending[0]
            return {
                "content": None,
                "tool_calls": [
                    {
                        "id": f"demo-{name}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            }

        observed = [m for m in messages if m["role"] == "tool"]
        if observed:
            lines = ["This is a **demo-mode** travel briefing (scripted tool choice, not an LLM):"]
            if date_resolution.status == "resolved":
                lines.append(f"- Trip window: {date_resolution.label} ({date_resolution.source})")
                for day in date_resolution.weekday_labels():
                    lines.append(f"  - {day['date']} is {day['weekday']} (authoritative)")
            for item in observed:
                data = json.loads(item["content"])
                weather = data.get("weather") if data.get("subagent") == "weather" else data
                if data.get("subagent") == "weather" and data.get("daily"):
                    weather = data
                if isinstance(weather, dict) and weather.get("daily"):
                    days = weather["daily"].get("time", [])
                    highs = weather["daily"].get("temperature_2m_max", [])
                    lines.append(
                        f"- Weather subagent ({data.get('city', city)}, "
                        f"{weather.get('mode', data.get('mode', 'unknown'))}):"
                    )
                    if weather.get("error") or data.get("error"):
                        lines.append(
                            f"  - Tool limitation/error: {weather.get('error') or data.get('error')}"
                        )
                    for d, h in zip(days, highs):
                        lines.append(f"  - {d}: high {h}°C")
                places = data.get("places")
                if isinstance(places, list):
                    lines.append(
                        f"- Attractions subagent matched: {data.get('count', len(places))}"
                    )
                    if not places:
                        lines.append(
                            "  - No matching attractions found in available results; "
                            "do not invent venues, hours, or ticket URLs."
                        )
                    for place in places[:5]:
                        syn = " [SYNTHETIC]" if place.get("is_synthetic") else ""
                        hist = " [HISTORICAL/CLOSED]" if place.get("is_historical") or place.get("is_operating") is False else ""
                        ver = place.get("verification") or {}
                        price_label = place.get("price_label")
                        if not price_label:
                            cost = place.get("estimated_cost_usd")
                            if cost is None:
                                price_label = "price unknown"
                            elif ver.get("price_verified") or place.get("price_verified"):
                                price_label = f"price verified ${cost}"
                            else:
                                price_label = f"price estimate (unverified) ${cost}"
                        lines.append(
                            f"  - {place.get('name')}{syn}{hist} "
                            f"({price_label}) "
                            f"{place.get('source_url')}"
                        )
                        if ver.get("operating_status") == "closed_or_historical":
                            lines.append(
                                "    - Verification: not operating / historical — do not schedule a current visit "
                                "or invent admission prices."
                            )
                routes = data.get("routes")
                if isinstance(routes, list) and data.get("subagent") == "transit":
                    lines.append(
                        f"- Transit subagent validated: {data.get('reachable_count', 0)}/"
                        f"{data.get('count', len(routes))} reachable from {data.get('city', city)}"
                    )
                    for route in routes[:5]:
                        status = "reachable" if route.get("reachable") else "not reachable"
                        dur = route.get("duration_sec")
                        dur_txt = f", ~{int(dur) // 60} min" if isinstance(dur, int) else ""
                        lines.append(f"  - {route.get('destination')}: {status}{dur_txt}")
                    if data.get("attribution"):
                        lines.append(f"- Transit attribution: {data.get('attribution')}")
                if item.get("name") == "validate_schedule":
                    lines.append("- Schedule validation:")
                    lines.append(
                        f"  - Status: {data.get('status')}"
                    )
                    lines.append(
                        f"  - Activities checked: "
                        f"{data.get('activities_checked')}"
                    )

                    for conflict in data.get("conflicts", []):
                        lines.append(
                            f"  - Conflict: {conflict}"
                        )

                    for warning in data.get("warnings", []):
                        lines.append(
                            f"  - Warning: {warning}"
                        )

                    if data.get("status") == "valid":
                        lines.append(
                            "  - Schedule passed the available checks."
                        )
                    else:
                        lines.append(
                            "  - Schedule is NOT fully verified; "
                            "review conflicts or missing information."
                        )

                if item.get("name") == "validate_budget":
                    lines.append("- Budget validation:")
                    lines.append(
                        f"  - Budget: ${data.get('budget_usd')}"
                    )
                    lines.append(
                        f"  - Known expenses (incl. unverified estimates): "
                        f"${data.get('known_total_usd')}"
                    )
                    lines.append(
                        f"  - Verified expenses only: "
                        f"${data.get('verified_known_total_usd')}"
                    )
                    lines.append(
                        f"  - Remaining after known expenses: "
                        f"${data.get('remaining_usd')}"
                    )
                    lines.append(
                        f"  - Status: {data.get('status')}"
                    )

                    for label in data.get("price_labels", []):
                        lines.append(f"  - {label}")

                    missing = data.get("missing_prices", [])
                    unverified = data.get("unverified_prices", [])
                    unknown = data.get("unknown_expenses", [])

                    if missing:
                        lines.append(
                            f"  - Missing admission prices: "
                            f"{'; '.join(missing)}"
                        )

                    if unverified:
                        lines.append(
                            f"  - Unverified admission estimates: "
                            f"{'; '.join(unverified)}"
                        )

                    if unknown:
                        lines.append(
                            f"  - Unknown expenses: "
                            f"{', '.join(unknown)}"
                        )

                    if not data.get("within_budget_confirmed"):
                        lines.append(
                            "  - Affordability is NOT confirmed; "
                            "missing/unverified prices keep this incomplete."
                        )

                if data.get("conflicts"):
                    lines.append(f"- Conflicts: {'; '.join(data['conflicts'])}")
            lines.append("For Milestone 2 grading, set AGENT_MODE=openai and capture a real LLM trace.")
            return {"content": "\n".join(lines), "tool_calls": []}

        return {
            "content": (
                "Demo mode supports travel weather/places/transit questions via subagents. "
                "Try: 'Plan a Boston weekend with museums and outdoors, no car.' "
                "For a real LLM baseline, set AGENT_MODE=openai and OPENAI_API_KEY."
            ),
            "tool_calls": [],
        }


class OpenAICompatibleModel:
    """Minimal OpenAI-compatible tool-calling client, using the Python standard library."""

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        key = os.getenv("OPENAI_API_KEY", "")
        if not key:
            raise RuntimeError("OPENAI_API_KEY is required when AGENT_MODE=openai")
        base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        payload = {
            "model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "tools": tools,
            "tool_choice": "auto",
        }
        request = urllib.request.Request(
            base + "/chat/completions",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                # Cloudflare (error 1010) blocks Python's default urllib User-Agent.
                "User-Agent": "TravelAgent/1.0 (+https://github.com/; urllib)",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as resp:
                result = json.loads(resp.read())
        except Exception as exc:
            raise RuntimeError(f"LLM API call failed: {exc}") from exc
        return result["choices"][0]["message"]


def get_model():
    return OpenAICompatibleModel() if os.getenv("AGENT_MODE", "demo").lower() == "openai" else DemoModel()
