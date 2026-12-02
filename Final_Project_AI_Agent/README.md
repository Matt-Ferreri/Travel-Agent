# Travel Planning Agent (Intro to GenAI Final Project)

Team: **Matthew Ferreri**, **Aashra Amatya**

LLM-driven agent that helps plan trips using weather + places tools, with a repeatable itinerary skill, MCP weather, permissions, and execution trees.

## What already works

- Streamlit UI with synthetic trip preferences
- Agent loop with step limit, permission gate, and `trace_id` events
- Subagents: `weather_subagent` (MCP Open-Meteo), `attractions_subagent` (OpenTripMap / fixture), `transit_subagent` (Transitous / fixture)
- Low-level tools: `mcp_get_weather`, `get_weather`, `lookup_places`, `plan_transit_route`
- Live weather for any city via Open-Meteo geocoding + forecast (`WEATHER_MODE=live`)
- Live public-transit routing via Transitous MOTIS (`TRANSIT_MODE=live`, no API key; fixture for offline tests)
- Repeatable skill: `itinerary_planning` (auto-selected for plan/trip prompts)
- Offline demo mode for tests (scripted — not the graded baseline)
- Optional OpenAI-compatible tool-calling path (`AGENT_MODE=openai`)
- Execution tree + JSON traces under `data/traces/`
- Validators: `validate_budget` (verified vs unverified/unknown admission labels; affordability only when `within_budget_confirmed`), `validate_schedule`, attraction operating-status checks, authoritative weekday labels
- Optional live hours/prices: `VERIFY_MODE=live` enriches every attractions hit via OSM Overpass (`opening_hours`) + best-effort official-site admission scrape (free; slow OK). Default `VERIFY_MODE=fixture` stays offline for eval.

Food/hotel booking features are **deferred stretch** (see `docs/MILESTONE2.md`); Milestone 2 focus is weather + places + itinerary.

## Quick start (Windows PowerShell)

```powershell
cd Final_Project_AI_Agent
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m unittest discover -s tests -v
streamlit run app.py
```

### Real-LLM baseline (required for Milestone 2)

1. Edit `.env`:
   - `AGENT_MODE=openai`
   - `OPENAI_API_KEY=...`
   - optional: `OPENAI_MODEL=gpt-4.1-mini`
   - optional: `WEATHER_MODE=live` for live Open-Meteo (any city)
   - optional: `PLACES_MODE=live` + `OPENTRIPMAP_API_KEY=...` for any-city attractions
   - optional: `TRANSIT_MODE=live` for Transitous public-transit routing (no key; non-commercial / open-source use — attribute [Transitous sources](https://transitous.org/sources/) and OpenStreetMap)
   - optional: `VERIFY_MODE=live` for Overpass hours + official-site price enrichment on every attractions result (no paid Places API; can be slow)
2. Run `streamlit run app.py`
3. Ask: *Plan a weekend in Boston for 2 adults and 1 child: museums and outdoors, no car. Check weather and suggest places.*
4. Submit `data/traces/<id>.json` and `data/traces/<id>.tree.txt`

### How to get the execution tree

1. Run the agent (Streamlit **Run agent**, or `python -c "from agent import run_agent; ..."`).
2. The UI shows **Execution tree** and saves:
   - `data/traces/<trace_id>.tree.txt` — readable tree (skill → LLM → tool → result → end)
   - `data/traces/<trace_id>.json` — full events including tool `result` payloads
3. For grading, use an `AGENT_MODE=openai` run (not demo).

## Project layout

| Path | Role |
|------|------|
| `app.py` | Streamlit UI |
| `agent.py` | Main loop + tracing + execution tree |
| `llm_client.py` | Demo controller or OpenAI-compatible LLM |
| `tools/registry.py` | Weather + places + transit + MCP weather tool |
| `skills/loader.py` | Discover / select / load skills |
| `skills/itinerary_planning/SKILL.md` | Repeatable itinerary procedure |
| `mcp_integration/client.py` | MCP stdio client |
| `mcp_integration/weather_server.py` | MCP weather server |
| `permissions/policy.py` | Allow / approval / deny |
| `memory/store.py` | Preference persistence |
| `data/processed/places.json` | Curated attractions |
| `data/raw/` | Weather + transit fixture snapshots |
| `docs/MILESTONE2.md` | Diagram labels + component plan |
| `subagents/` | Weather, attractions, and transit subagents |

## Hours + prices verification

- Default `VERIFY_MODE=fixture` — no Overpass/official HTTP during attractions enrichment (checkpoint eval stays reproducible).
- `VERIFY_MODE=live` — for each returned place: query OSM Overpass for `opening_hours` (and `website` tags), then best-effort scrape admission prices from a non-Wikipedia official URL. MFA keeps a dedicated high-confidence parser when Overpass is live.
- Unverified hours/prices stay unknown — the agent must not invent them. Attribute OpenStreetMap when Overpass data is used.

## Transit routing (Transitous)

- Default `TRANSIT_MODE=fixture` uses `data/raw/transitous_boston_sample.json` (offline / tests).
- `TRANSIT_MODE=live` calls `https://api.transitous.org/api/v6/plan` (MOTIS). No API key.
- Usage policy: open-source, non-commercial, light traffic; send a proper `User-Agent`; attribute [Transitous sources](https://transitous.org/sources/) and OpenStreetMap.
- Validate only selected itinerary stops — do not blast a full POI matrix.

## Safety

Use synthetic preferences only. Do not commit `.env`, credentials, or private travel data. Label fixture/sample data in answers. Booking/email/charge actions are blocked pending approval.
