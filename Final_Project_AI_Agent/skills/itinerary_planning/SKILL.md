# Itinerary Planning Skill

## When to use
When the user asks to plan or revise a multi-day trip with preferences, budget, or constraints.

## Procedure
1. Load saved trip preferences from memory (already injected into context).
2. Resolve trip dates **before** weather: use the resolved window injected by the runtime when present. Explicit calendar dates win; otherwise relative phrases (`today`, `tomorrow`, `in 2 days`, `next 3 days`, `next Friday`, `next week`) or `weekend` (upcoming Sat–Sun). Use the injected **weekday labels exactly** — never invent day-of-week names. If dates are still unclear, ask — do not call weather yet.
3. Call `weather_subagent` for the destination with `start_date` / `end_date` (and enough `forecast_days` to cover that window).
4. Call `attractions_subagent` with interests and `transit_friendly_only=true` when transportation is `no_car` (delegates to OpenTripMap live or the Boston places fixture). Prefer places with verification metadata; skip closed/historical/not-operating venues. When live verification ran, use `hours_verified` / `price_verified` and official sources; if enrichment failed, say hours/prices are unknown — never treat missing Overpass data as open all day or invent ticket prices. **City lock:** always pass the user's requested destination city — never switch to `home_city` or another city to “fill in” results. If `count` is 0, `places` is empty, or the tool errors for that city, stop place planning, say places are unavailable for that city, and do **not** retry `attractions_subagent` / `transit_subagent` for a different city or invent venues.
5. When transportation is `no_car` or `transit_ok`, call `transit_subagent` for the same city. Pass destination `lat`/`lon` from attractions results when available (otherwise city + interests). Use durations/transfers to order nearby stops on each day; do not invent routes. Skip transit if attractions returned no usable places for the requested city.
6. Draft a day-by-day outline from subagent/tool results only — do not invent venues, hours, prices, or transit times. Align days to the resolved trip dates and weekday labels. If attractions were empty/unavailable, do not produce a fake itinerary for another city.
7. Call `validate_schedule` on the proposed visit slots (date, start/end, and opening hours when known). Resolve conflicts before presenting a final plan.
8. Call `validate_budget` with selected attractions and the known `budget_usd` (request or profile). Pass traveler counts and each stop's `price_verified` flag from attraction verification. Use `null` for unknown food/transport/lodging — never invent prices. Quote `price_labels` (verified / estimate unverified / unknown). Only claim affordable when `within_budget_confirmed` is true; otherwise say the estimate is incomplete.
9. Cite `source_url` for each recommended place. Prefer non-Wikipedia citations when available (official site, tourism board, Maps/listing pages, OpenTripMap hours, ticket vendors). Wikipedia is fine to confirm a place exists and match interests — still recommend Wiki-only places rather than skipping them — but do not treat it as authoritative for hours, prices, or open/closed status; say those details are unverified and must be confirmed on a trusted source. Label fixtures/synthetic records. Credit Transitous / OpenStreetMap when transit routes are used.
10. If constraints conflict (e.g., no-car + car-only hike, unreachable transit, closed attraction, over-budget known costs), flag the conflict using tool/`conflicts` / notes and offer alternatives.

## Notes
- Prefer subagents (`weather_subagent`, `attractions_subagent`, `transit_subagent`) plus validators (`validate_schedule`, `validate_budget`) over inventing checks in prose.
- Validate only selected itinerary stops with transit (keep API volume low); do not request a full matrix of every POI pair.
- Never assume "next 3 days" when the user said weekend or gave specific dates.
- Empty/error attractions for the requested city is a hard stop for place recommendations — report the gap; do not pivot cities.
- Stay in travel-planning scope; refuse booking/email/payments without approval tools.
