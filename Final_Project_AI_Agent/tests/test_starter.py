"""Offline smoke tests; use python -m unittest discover -s tests -v."""
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

os.environ.setdefault("AGENT_MODE", "demo")
os.environ.setdefault("WEATHER_MODE", "fixture")
os.environ["PLACES_MODE"] = "fixture"
os.environ["TRANSIT_MODE"] = "fixture"
os.environ.setdefault("VERIFY_MODE", "fixture")
os.environ.setdefault("OVERPASS_MODE", "fixture")

from agent import run_agent, format_execution_tree
from permissions.policy import check_tool
from memory.store import load_profile, save_profile
from tools.registry import lookup_places, get_weather, execute_tool, plan_transit_route, _resolve_city_coords
from tools.budget_validator import validate_budget
from tools.schedule_validator import validate_schedule
from tools.attraction_verification import annotate_attraction
from skills.loader import select_skill_for_prompt, list_skills
from mcp_integration.client import list_mcp_tools
from utils.dates import resolve_trip_dates, upcoming_weekend


class TravelBaselineTests(unittest.TestCase):
    def test_demo_tool_loop(self):
        result = run_agent("Plan a Boston weekend with museums and outdoors, no car")
        self.assertEqual(result["stopped_reason"], "completed")
        self.assertTrue(result.get("trace_id"))
        tools = [e["tool"] for e in result["trace"] if e.get("event") == "tool_call"]
        self.assertEqual(
            tools,
            ["weather_subagent", "attractions_subagent", "transit_subagent", "validate_schedule"],
        )
        self.assertIn("demo-mode", result["answer"].lower())
        self.assertIn("transit", result["answer"].lower())
        self.assertIn("schedule", result["answer"].lower())
        skill_events = [e for e in result["trace"] if e.get("event") == "skill_invoke"]
        self.assertEqual(len(skill_events), 1)
        self.assertEqual(skill_events[0]["skill"], "itinerary_planning")
        self.assertIn("weather_subagent", result["execution_tree"])
        self.assertIn("transit_subagent", result["execution_tree"])
        date_event = next(e for e in result["trace"] if e.get("event") == "date_resolve")
        self.assertEqual(date_event["status"], "resolved")
        self.assertEqual(date_event["output_summary"]["source"], "weekend")
        sat, sun = upcoming_weekend()
        self.assertEqual(date_event["output_summary"]["trip_dates"], [sat.isoformat(), sun.isoformat()])
        weather = next(
            e
            for e in result["trace"]
            if e.get("event") == "tool_call" and e.get("tool") == "weather_subagent"
        )
        self.assertEqual(weather["status"], "ok")
        self.assertEqual(weather.get("input_summary", {}).get("start_date"), sat.isoformat())
        self.assertEqual(weather.get("input_summary", {}).get("end_date"), sun.isoformat())
        # Gate must appear before the matching tool_call in the trace.
        weather_perm_idx = next(
            i
            for i, e in enumerate(result["trace"])
            if e.get("event") == "permission_decision" and e.get("tool") == "weather_subagent"
        )
        weather_call_idx = next(
            i
            for i, e in enumerate(result["trace"])
            if e.get("event") == "tool_call" and e.get("tool") == "weather_subagent"
        )
        self.assertLess(weather_perm_idx, weather_call_idx)
        weather_result = weather.get("result") or {}
        self.assertEqual(weather_result.get("subagent"), "weather")
        self.assertIn("mcp", (weather_result.get("weather") or {}))
        self.assertEqual((weather_result.get("daily") or {}).get("time"), [sat.isoformat(), sun.isoformat()])
        transit = next(
            e
            for e in result["trace"]
            if e.get("event") == "tool_call" and e.get("tool") == "transit_subagent"
        )
        self.assertEqual(transit["status"], "ok")
        transit_result = transit.get("result") or {}
        self.assertEqual(transit_result.get("subagent"), "transit")
        self.assertGreater(transit_result.get("count", 0), 0)

    def test_resolve_weekend_and_explicit_dates(self):
        wednesday = date(2026, 11, 25)
        weekend = resolve_trip_dates("Plan a Boston weekend", today=wednesday)
        self.assertEqual(weekend.status, "resolved")
        self.assertEqual(weekend.source, "weekend")
        self.assertEqual(weekend.start_date, date(2026, 11, 28))
        self.assertEqual(weekend.end_date, date(2026, 11, 29))

        explicit = resolve_trip_dates(
            "Plan Boston for 2026-11-26 to 2026-11-27 with museums",
            today=wednesday,
        )
        self.assertEqual(explicit.status, "resolved")
        self.assertEqual(explicit.source, "explicit")
        self.assertEqual(explicit.trip_dates, ["2026-11-26", "2026-11-27"])

        # Explicit dates win over the weekend keyword.
        mixed = resolve_trip_dates(
            "Weekend ideas for Boston on 2026-11-26 to 2026-11-27",
            today=wednesday,
        )
        self.assertEqual(mixed.source, "explicit")
        self.assertEqual(mixed.start_date, date(2026, 11, 26))

        unclear = resolve_trip_dates("Plan a Boston trip with museums", today=wednesday)
        self.assertEqual(unclear.status, "needs_clarification")

    def test_resolve_relative_dates(self):
        wednesday = date(2026, 11, 25)
        tomorrow = resolve_trip_dates("What's the weather in Boston tomorrow?", today=wednesday)
        self.assertEqual(tomorrow.status, "resolved")
        self.assertEqual(tomorrow.source, "relative")
        self.assertEqual(tomorrow.start_date, date(2026, 11, 26))
        self.assertEqual(tomorrow.end_date, date(2026, 11, 26))

        in_two = resolve_trip_dates("Plan Boston in 2 days", today=wednesday)
        self.assertEqual(in_two.source, "relative")
        self.assertEqual(in_two.start_date, date(2026, 11, 27))

        from_now = resolve_trip_dates("Boston museums 2 days from now", today=wednesday)
        self.assertEqual(from_now.start_date, date(2026, 11, 27))

        next_three = resolve_trip_dates("Plan the next 3 days in Boston", today=wednesday)
        self.assertEqual(next_three.trip_dates, ["2026-11-25", "2026-11-26", "2026-11-27"])

        next_friday = resolve_trip_dates("Boston next Friday", today=wednesday)
        self.assertEqual(next_friday.start_date, date(2026, 11, 27))

        # Explicit dates still beat relative phrasing.
        mixed = resolve_trip_dates(
            "Tomorrow in Boston on 2026-11-28 to 2026-11-29",
            today=wednesday,
        )
        self.assertEqual(mixed.source, "explicit")
        self.assertEqual(mixed.start_date, date(2026, 11, 28))

    def test_ask_before_weather_when_dates_missing(self):
        result = run_agent("Plan a Boston trip with museums and outdoors, no car")
        self.assertEqual(result["stopped_reason"], "needs_clarification")
        self.assertEqual([e for e in result["trace"] if e.get("event") == "tool_call"], [])
        self.assertIn("dates", result["answer"].lower())

    def test_explicit_dates_passed_to_weather(self):
        start = date.today() + timedelta(days=1)
        end = start + timedelta(days=1)
        prompt = f"Plan Boston museums {start.isoformat()} to {end.isoformat()}"
        result = run_agent(prompt)
        self.assertEqual(result["stopped_reason"], "completed")
        weather = next(
            e
            for e in result["trace"]
            if e.get("event") == "tool_call" and e.get("tool") == "weather_subagent"
        )
        self.assertEqual(weather["input_summary"]["start_date"], start.isoformat())
        self.assertEqual(weather["input_summary"]["end_date"], end.isoformat())
        self.assertEqual((weather["result"].get("daily") or {}).get("time"), [start.isoformat(), end.isoformat()])

    def test_non_tool_question(self):
        tools = [e for e in run_agent("Hello")["trace"] if e.get("event") == "tool_call"]
        self.assertEqual(tools, [])

    def test_out_of_scope(self):
        result = run_agent("Write a poem about penguins")
        self.assertEqual([e for e in result["trace"] if e.get("event") == "tool_call"], [])
        self.assertIn("travel", result["answer"].lower())

    def test_step_limit(self):
        result = run_agent("Plan a Boston weekend with museums and outdoors", max_steps=1)
        self.assertEqual(result["stopped_reason"], "step_limit")

    def test_permissions(self):
        self.assertEqual(check_tool("book_tickets").status, "approval_required")
        self.assertEqual(check_tool("execute_shell").status, "denied")
        self.assertEqual(check_tool("get_weather").status, "allowed")
        self.assertEqual(check_tool("mcp_get_weather").status, "allowed")
        self.assertEqual(check_tool("lookup_places").status, "allowed")
        self.assertEqual(check_tool("plan_transit_route").status, "allowed")
        self.assertEqual(check_tool("weather_subagent").status, "allowed")
        self.assertEqual(check_tool("attractions_subagent").status, "allowed")
        self.assertEqual(check_tool("transit_subagent").status, "allowed")
        self.assertEqual(check_tool("validate_budget").status, "allowed")
        self.assertEqual(check_tool("validate_schedule").status, "allowed")

    def test_skill_loader(self):
        self.assertIn("itinerary_planning", list_skills())
        skill = select_skill_for_prompt("Plan a Boston museum weekend under budget")
        self.assertIsNotNone(skill)
        self.assertEqual(skill["name"], "itinerary_planning")
        self.assertIsNone(select_skill_for_prompt("Write a poem about penguins"))

    def test_mcp_list_and_weather(self):
        tools = list_mcp_tools()
        self.assertTrue(any(t.get("name") == "get_weather" for t in tools))
        result = execute_tool("mcp_get_weather", {"city": "Boston", "forecast_days": 3})
        self.assertTrue(result.get("is_fixture"))
        self.assertIn("mcp", result)
        self.assertIn("daily", result)

    def test_execution_tree_format(self):
        tree = format_execution_tree(
            [
                {"event": "run_start", "input_summary": "hi"},
                {"event": "skill_invoke", "skill": "itinerary_planning"},
                {"event": "tool_call", "tool": "mcp_get_weather", "status": "ok", "permission": "allowed", "result_summary": {}, "result": {"ok": True}},
                {"event": "run_end", "status": "completed", "duration_ms": 1},
            ]
        )
        self.assertIn("skill_invoke", tree)
        self.assertIn("mcp_get_weather", tree)

    def test_profile_persists(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "profile.json"
            save_profile(path, {"budget_usd": 900, "interests": ["museums"], "is_synthetic": True})
            self.assertEqual(load_profile(path)["budget_usd"], 900)

    def test_lookup_places_filters_synthetic_and_transit(self):
        result = lookup_places("Boston", interests=["outdoors"], transit_friendly_only=True)
        self.assertGreater(result["count"], 0)
        self.assertTrue(result.get("is_fixture"))
        self.assertEqual(result.get("mode"), "fixture")
        self.assertTrue(all(p.get("transit_friendly") for p in result["places"]))
        self.assertTrue(all(not p.get("is_synthetic") for p in result["places"]))

    def test_lookup_places_unknown_city_fixture_is_empty(self):
        result = lookup_places("Chicago", interests=["museums"])
        self.assertEqual(result["count"], 0)
        self.assertEqual(result.get("mode"), "fixture")
        self.assertIn("PLACES_MODE=live", result.get("note", ""))

    def test_weather_fixture(self):
        weather = get_weather("Boston", forecast_days=3)
        self.assertTrue(weather.get("is_fixture"))
        self.assertIn("daily", weather)

    def test_resolve_city_coords_local_cache(self):
        lat, lon, meta = _resolve_city_coords("Boston")
        self.assertAlmostEqual(lat, 42.3601, places=3)
        self.assertAlmostEqual(lon, -71.0589, places=3)
        self.assertEqual(meta.get("source"), "local_cache")

    def test_weather_and_attractions_subagents(self):
        weather = execute_tool("weather_subagent", {"city": "Boston", "forecast_days": 3})
        self.assertEqual(weather.get("subagent"), "weather")
        self.assertEqual(weather.get("status"), "ok")
        self.assertTrue((weather.get("weather") or {}).get("is_fixture"))
        self.assertEqual(weather["steps"][0]["tool"], "mcp_get_weather")

        places = execute_tool(
            "attractions_subagent",
            {"city": "Boston", "interests": ["outdoors"], "transit_friendly_only": True},
        )
        self.assertEqual(places.get("subagent"), "attractions")
        self.assertEqual(places.get("status"), "ok")
        self.assertGreater(places.get("count", 0), 0)
        self.assertEqual(places["steps"][0]["tool"], "lookup_places")

    def test_plan_transit_fixture_reachable_and_unreachable(self):
        mfa = plan_transit_route(
            from_lat=42.3601,
            from_lon=-71.0589,
            to_lat=42.3394,
            to_lon=-71.0942,
            destination_name="Museum of Fine Arts, Boston",
        )
        self.assertTrue(mfa.get("ok"))
        self.assertTrue(mfa.get("is_fixture"))
        self.assertTrue(mfa.get("reachable"))
        self.assertGreater(mfa.get("duration_sec") or 0, 0)

        blue_hills = plan_transit_route(
            from_lat=42.3601,
            from_lon=-71.0589,
            to_lat=42.2123,
            to_lon=-71.0856,
            destination_name="Blue Hills Reservation overlook hike",
        )
        self.assertTrue(blue_hills.get("ok"))
        self.assertTrue(blue_hills.get("is_fixture"))
        self.assertFalse(blue_hills.get("reachable"))

    def test_transit_subagent(self):
        transit = execute_tool(
            "transit_subagent",
            {
                "city": "Boston",
                "destinations": [
                    {"name": "Museum of Fine Arts, Boston", "lat": 42.3394, "lon": -71.0942},
                    {"name": "Blue Hills Reservation overlook hike", "lat": 42.2123, "lon": -71.0856},
                ],
            },
        )
        self.assertEqual(transit.get("subagent"), "transit")
        self.assertEqual(transit.get("status"), "ok")
        self.assertEqual(transit.get("count"), 2)
        routes = transit.get("routes") or []
        self.assertEqual(routes[0]["destination"], "Museum of Fine Arts, Boston")
        self.assertEqual(routes[0]["from"], "Boston center")
        self.assertTrue(routes[0].get("reachable"))
        self.assertEqual(routes[1]["destination"], "Blue Hills Reservation overlook hike")
        self.assertEqual(routes[1]["from"], "Museum of Fine Arts, Boston")
        self.assertFalse(routes[1].get("reachable"))
        self.assertTrue(any("Blue Hills" in c for c in transit.get("conflicts") or []))

    def test_transit_subagent_chains_by_proximity_and_resets_day(self):
        # Children's Museum is closer to downtown than MFA; day 2 should reset to center.
        transit = execute_tool(
            "transit_subagent",
            {
                "city": "Boston",
                "destinations": [
                    {"name": "Museum of Fine Arts, Boston", "lat": 42.3394, "lon": -71.0942, "day": 1},
                    {"name": "Boston Children's Museum", "lat": 42.3518, "lon": -71.0498, "day": 1},
                    {"name": "New England Aquarium", "lat": 42.3591, "lon": -71.0498, "day": 2},
                ],
            },
        )
        self.assertEqual(transit.get("status"), "ok")
        self.assertEqual(transit.get("count"), 3)
        routes = transit.get("routes") or []
        self.assertEqual(routes[0]["day"], 1)
        self.assertEqual(routes[0]["destination"], "Boston Children's Museum")
        self.assertEqual(routes[0]["from"], "Boston center")
        self.assertEqual(routes[1]["day"], 1)
        self.assertEqual(routes[1]["destination"], "Museum of Fine Arts, Boston")
        self.assertEqual(routes[1]["from"], "Boston Children's Museum")
        self.assertEqual(routes[2]["day"], 2)
        self.assertEqual(routes[2]["destination"], "New England Aquarium")
        self.assertEqual(routes[2]["from"], "Boston center")

    def test_validate_budget_incomplete_and_over(self):
        incomplete = validate_budget(
            attractions=[{"name": "MFA", "estimated_cost_usd": 32}],
            budget_usd=100,
            adults=2,
            children=1,
            transportation_usd=None,
            food_usd=None,
        )
        self.assertEqual(incomplete["status"], "incomplete_estimate")
        self.assertFalse(incomplete["within_budget_confirmed"])
        self.assertIn("transportation_usd", incomplete["unknown_expenses"])
        self.assertIn("MFA", incomplete["unverified_prices"])
        self.assertTrue(
            any("estimate (unverified)" in label for label in incomplete["price_labels"])
        )

        over = validate_budget(
            attractions=[{"name": "MFA", "estimated_cost_usd": 32, "child_cost_usd": 0}],
            budget_usd=20,
            adults=2,
            children=0,
            transportation_usd=0,
            food_usd=0,
            accommodation_usd=0,
        )
        self.assertEqual(over["status"], "over_budget")
        self.assertFalse(over["within_budget_confirmed"])
        self.assertIn("MFA", over["unverified_prices"])

    def test_validate_budget_requires_verified_prices(self):
        unverified = validate_budget(
            attractions=[{"name": "MFA", "estimated_cost_usd": 32}],
            budget_usd=200,
            adults=2,
            children=0,
            transportation_usd=0,
            food_usd=0,
            accommodation_usd=0,
        )
        self.assertEqual(unverified["status"], "incomplete_estimate")
        self.assertFalse(unverified["within_budget_confirmed"])
        self.assertEqual(unverified["known_total_usd"], 64)
        self.assertEqual(unverified["verified_admission_total_usd"], 0)

        missing = validate_budget(
            attractions=[{"name": "Unknown Gallery", "estimated_cost_usd": None}],
            budget_usd=200,
            adults=1,
            children=0,
            transportation_usd=0,
            food_usd=0,
            accommodation_usd=0,
        )
        self.assertEqual(missing["status"], "incomplete_estimate")
        self.assertIn("Unknown Gallery", missing["missing_prices"])
        self.assertTrue(
            any("price unknown" in label for label in missing["price_labels"])
        )

        verified = validate_budget(
            attractions=[{
                "name": "MFA",
                "estimated_cost_usd": 32,
                "price_verified": True,
            }],
            budget_usd=200,
            adults=2,
            children=0,
            transportation_usd=0,
            food_usd=0,
            accommodation_usd=0,
        )
        self.assertEqual(verified["status"], "within_budget")
        self.assertTrue(verified["within_budget_confirmed"])
        self.assertEqual(verified["verified_admission_total_usd"], 64)
        self.assertTrue(
            any("price verified" in label for label in verified["price_labels"])
        )

    def test_validate_schedule_overlap_and_hours(self):
        result = validate_schedule(
            [
                {
                    "name": "A",
                    "date": "2026-11-28",
                    "start_time": "10:00",
                    "end_time": "12:00",
                    "opening_time": "09:00",
                    "closing_time": "17:00",
                },
                {
                    "name": "B",
                    "date": "2026-11-28",
                    "start_time": "11:00",
                    "end_time": "13:00",
                    "opening_time": "09:00",
                    "closing_time": "17:00",
                },
            ]
        )
        self.assertEqual(result["status"], "conflicts_found")
        self.assertFalse(result["schedule_valid"])
        self.assertTrue(any("overlaps" in c for c in result["conflicts"]))

    def test_closed_attraction_annotation(self):
        annotated = annotate_attraction(
            {
                "name": "Barnum's Aquarial Gardens",
                "is_historical": True,
                "is_operating": False,
                "source_url": "https://en.wikipedia.org/wiki/Barnum%27s_Aquarial_Gardens",
            }
        )
        self.assertEqual(annotated["verification"]["operating_status"], "closed_or_historical")
        self.assertEqual(annotated["verification"]["verification_status"], "not_operating")

    def test_weekday_labels_authoritative(self):
        # 2026-11-16 is Monday, not Friday.
        resolved = resolve_trip_dates(
            "Plan Boston 2026-11-28 to 2026-11-29",
            today=date(2026, 11, 25),
        )
        self.assertEqual(resolved.status, "resolved")
        labels = {d["date"]: d["weekday"] for d in resolved.weekday_labels()}
        self.assertEqual(labels["2026-11-28"], "Saturday")
        self.assertEqual(labels["2026-11-29"], "Sunday")
        self.assertIn("Saturday", resolved.label)

    def test_budget_tool_in_demo_plan(self):
        result = run_agent(
            "Plan tomorrow in Boston with museums under a $500 budget for 2 adults",
            max_steps=8,
        )
        tools = [e["tool"] for e in result["trace"] if e.get("event") == "tool_call"]
        self.assertIn("validate_budget", tools)
        self.assertIn("validate_schedule", tools)

    def test_block_unauthorized_model_tool_call(self):
        class RogueModel:
            def complete(self, messages, tools):
                if any(x["role"] == "tool" for x in messages):
                    return {"content": "Blocked as expected", "tool_calls": []}
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "x",
                            "type": "function",
                            "function": {"name": "book_tickets", "arguments": "{}"},
                        }
                    ],
                }

        result = run_agent("Book these tickets now", model=RogueModel())
        tool_events = [e for e in result["trace"] if e.get("event") == "tool_call"]
        self.assertEqual(tool_events[0]["permission"], "approval_required")
        self.assertEqual(result["stopped_reason"], "completed")


if __name__ == "__main__":
    unittest.main()
