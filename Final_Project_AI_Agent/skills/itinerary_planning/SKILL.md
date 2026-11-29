# Itinerary Planning Skill

## When to use
When the user asks to plan or revise a multi-day trip with preferences, budget, or constraints.

## Procedure
1. Load saved trip preferences from memory (already injected into context).
2. Resolve trip dates **before** weather: use the resolved window injected by the runtime when present. Explicit calendar dates win; otherwise relative phrases (`today`, `tomorrow`, `in 2 days`, `next 3 days`, `next Friday`, `next week`) or `weekend` (upcoming Sat–Sun). If dates are still unclear, ask — do not call weather yet.
3. Call `weather_subagent` for the destination with `start_date` / `end_date` (and enough `forecast_days` to cover that window).
4. Call `attractions_subagent` with interests and `transit_friendly_only=true` when transportation is `no_car` (delegates to OpenTripMap live or the Boston places fixture).
5. When transportation is `no_car` or `transit_ok`, call `transit_subagent` for the same city. Pass destination `lat`/`lon` from attractions results when available (otherwise city + interests). Use durations/transfers to order nearby stops on each day; do not invent routes.
6. Draft a day-by-day outline from subagent/tool results only — do not invent venues, hours, prices, or transit times. Align days to the resolved trip dates.
7. Check rough cost totals against `budget_usd` (do not invent prices).
8. Cite `source_url` for each recommended place. Prefer non-Wikipedia citations when available (official site, tourism board, Maps/listing pages, OpenTripMap hours, ticket vendors). Wikipedia is fine to confirm a place exists and match interests — still recommend Wiki-only places rather than skipping them — but do not treat it as authoritative for hours, prices, or open/closed status; say those details are unverified and must be confirmed on a trusted source. Label fixtures/synthetic records. Credit Transitous / OpenStreetMap when transit routes are used.
9. If constraints conflict (e.g., no-car + car-only hike, or unreachable transit), flag the conflict using subagent `conflicts` / notes and offer alternatives.

## Notes
- Prefer subagents (`weather_subagent`, `attractions_subagent`, `transit_subagent`) over direct `mcp_get_weather` / `lookup_places` / `plan_transit_route`.
- Validate only selected itinerary stops with transit (keep API volume low); do not request a full matrix of every POI pair.
- Never assume "next 3 days" when the user said weekend or gave specific dates.
- Stay in travel-planning scope; refuse booking/email/payments without approval tools.
