"""Offline tests for Overpass hours + official price enrichment."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.attraction_verification import (
    enrich_place_hours_prices,
    enrich_places,
    is_official_candidate_url,
    parse_generic_admission_prices,
    resolve_official_url,
)
from tools.overpass_hours import (
    build_overpass_batch_query,
    evaluate_opening_hours_window,
    lookup_opening_hours,
    lookup_opening_hours_batch,
    parse_opening_hours_weekly,
    select_best_overpass_element,
)

ROOT = Path(__file__).resolve().parent.parent
OVERPASS_FIXTURE = ROOT / "data" / "raw" / "overpass_boston_sample.json"
PRICE_HTML = ROOT / "data" / "raw" / "official_price_sample.html"


class OpeningHoursParserTests(unittest.TestCase):
    def test_parse_weekday_span(self):
        weekly = parse_opening_hours_weekly("Mo-Fr 09:00-17:00; Sa-Su 10:00-16:00")
        self.assertIsNotNone(weekly)
        assert weekly is not None
        self.assertEqual(weekly[0], [("09:00", "17:00")])  # Monday
        self.assertEqual(weekly[5], [("10:00", "16:00")])  # Saturday
        self.assertEqual(weekly[6], [("10:00", "16:00")])  # Sunday

    def test_parse_24_7(self):
        weekly = parse_opening_hours_weekly("24/7")
        self.assertIsNotNone(weekly)
        assert weekly is not None
        self.assertEqual(weekly[2], [("00:00", "24:00")])

    def test_parse_off_day(self):
        weekly = parse_opening_hours_weekly("Tu-Su 10:00-17:00; Mo off")
        self.assertIsNotNone(weekly)
        assert weekly is not None
        self.assertIsNone(weekly[0])  # Monday closed
        self.assertEqual(weekly[1], [("10:00", "17:00")])

    def test_reject_seasonal(self):
        self.assertIsNone(parse_opening_hours_weekly("Jan-Mar Mo-Fr 09:00-17:00"))

    def test_evaluate_window(self):
        # 2026-11-30 is Monday; 2026-12-05 is Saturday
        result = evaluate_opening_hours_window(
            "Mo-Fr 09:00-17:00; Sa-Su off",
            "2026-11-30",
            "2026-12-05",
        )
        self.assertTrue(result["hours_verified"])
        self.assertEqual(result["dates"]["2026-11-30"]["status"], "scheduled_open")
        self.assertEqual(result["dates"]["2026-12-05"]["status"], "scheduled_closed")


class OverpassFixtureTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads(OVERPASS_FIXTURE.read_text(encoding="utf-8"))

    def test_select_best_by_name(self):
        best = select_best_overpass_element(
            self.payload["elements"],
            lat=42.3394,
            lon=-71.0942,
            name="Museum of Fine Arts, Boston",
        )
        self.assertIsNotNone(best)
        assert best is not None
        self.assertIn("Museum of Fine Arts", (best.get("tags") or {}).get("name", ""))

    def test_lookup_with_injected_payload(self):
        result = lookup_opening_hours(
            42.3394,
            -71.0942,
            name="Museum of Fine Arts",
            start_date="2026-12-01",
            end_date="2026-12-02",
            payload=self.payload,
        )
        self.assertTrue(result["hours_verified"])
        self.assertEqual(result["mode"], "injected")
        self.assertIn("2026-12-01", result["dates"])
        self.assertTrue(str(result.get("website") or "").startswith("https://www.mfa.org"))


class OfficialPriceTests(unittest.TestCase):
    def test_parse_sample_html(self):
        html = PRICE_HTML.read_text(encoding="utf-8")
        parsed = parse_generic_admission_prices(html)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["prices_usd"]["adults"], 28.0)
        self.assertEqual(parsed["prices_usd"]["children"], 12.0)

    def test_resolve_skips_wikipedia(self):
        self.assertFalse(
            is_official_candidate_url("https://en.wikipedia.org/wiki/Boston_Common")
        )
        url = resolve_official_url(
            {"source_url": "https://en.wikipedia.org/wiki/Foo"},
            overpass_website="https://www.bostonchildrensmuseum.org/",
        )
        self.assertEqual(url, "https://www.bostonchildrensmuseum.org/")


class EnrichmentModeTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads(OVERPASS_FIXTURE.read_text(encoding="utf-8"))
        self.html = PRICE_HTML.read_text(encoding="utf-8")
        self.place = {
            "name": "Museum of Fine Arts, Boston",
            "lat": 42.3394,
            "lon": -71.0942,
            "source_url": "https://www.mfa.org/visit",
            "estimated_cost_usd": None,
        }

    def test_fixture_mode_skips_enrichment(self):
        with patch.dict(os.environ, {"VERIFY_MODE": "fixture"}, clear=False):
            enriched = enrich_place_hours_prices(
                self.place,
                start_date="2026-12-01",
                end_date="2026-12-02",
                overpass_payload=self.payload,
                price_html=self.html,
                skip_network_pause=True,
            )
        self.assertFalse(enriched["verification"]["hours_verified"])
        self.assertEqual(enriched["verification"].get("enrichment"), "skipped_fixture_mode")

    def test_live_mode_enriches_from_fixtures(self):
        with patch.dict(
            os.environ,
            {"VERIFY_MODE": "live", "OVERPASS_MODE": "fixture"},
            clear=False,
        ):
            enriched = enrich_place_hours_prices(
                self.place,
                start_date="2026-12-01",
                end_date="2026-12-02",
                overpass_payload=self.payload,
                price_html=self.html,
                skip_network_pause=True,
            )
        self.assertTrue(enriched["verification"]["hours_verified"])
        self.assertTrue(enriched["verification"]["price_verified"])
        self.assertEqual(enriched["estimated_cost_usd"], 28.0)
        self.assertEqual(
            enriched["verification"]["verification_status"],
            "hours_and_price_verified",
        )

    def test_attractions_subagent_fixture_verify_stays_offline(self):
        from subagents.attractions_agent import run_attractions_subagent

        with patch.dict(
            os.environ,
            {
                "VERIFY_MODE": "fixture",
                "PLACES_MODE": "fixture",
                "OVERPASS_MODE": "fixture",
            },
            clear=False,
        ):
            result = run_attractions_subagent(
                city="Boston",
                interests=["museums"],
                start_date="2026-12-01",
                end_date="2026-12-02",
            )
        self.assertEqual(result["status"], "ok")
        self.assertGreater(result.get("count") or 0, 0)
        summary = result.get("enrichment") or {}
        self.assertEqual(summary.get("verify_mode"), "fixture")
        self.assertEqual(summary.get("hours_ok"), 0)
        self.assertEqual(summary.get("prices_ok"), 0)


class BatchAndPriceCapTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads(OVERPASS_FIXTURE.read_text(encoding="utf-8"))
        self.html = PRICE_HTML.read_text(encoding="utf-8")

    def test_batch_query_unions_points(self):
        query = build_overpass_batch_query(
            [(42.3394, -71.0942), (42.3601, -71.0589)],
            radius_m=80,
        )
        self.assertIn("around:80,42.3394,-71.0942", query)
        self.assertIn("around:80,42.3601,-71.0589", query)
        self.assertEqual(query.count('["opening_hours"]'), 6)

    def test_lookup_opening_hours_batch_from_injected_payload(self):
        places = [
            {
                "name": "Museum of Fine Arts, Boston",
                "lat": 42.3394,
                "lon": -71.0942,
            },
            {
                "name": "Unrelated Far Away",
                "lat": 0.0,
                "lon": 0.0,
            },
        ]
        results, meta = lookup_opening_hours_batch(
            places,
            start_date="2026-12-01",
            end_date="2026-12-02",
            payload=self.payload,
        )
        self.assertEqual(meta.get("mode"), "injected")
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0]["hours_verified"])
        self.assertFalse(results[1]["hours_verified"])

    def test_enrich_places_batches_hours_and_caps_price_scrapes(self):
        places = [
            {
                "name": f"Venue {i}",
                "lat": 42.34 + i * 0.001,
                "lon": -71.09,
                "source_url": f"https://example{i}.org/visit",
                "estimated_cost_usd": None,
            }
            for i in range(5)
        ]
        # Ensure MFA fixture can still verify hours for first place if coords match.
        places[0] = {
            "name": "Museum of Fine Arts, Boston",
            "lat": 42.3394,
            "lon": -71.0942,
            "source_url": "https://www.mfa.org/visit",
            "estimated_cost_usd": None,
        }

        fetch_calls: list[str] = []

        def fake_verify_official_prices(url, html=None):
            fetch_calls.append(url)
            return {
                "source_url": url,
                "retrieved_at": "2026-12-01T00:00:00+00:00",
                "price_verified": True,
                "ticket_type": "General Admission",
                "prices_usd": {"adults": 20.0},
                "status": "general_admission_prices_checked",
            }

        with patch.dict(
            os.environ,
            {
                "VERIFY_MODE": "live",
                "OVERPASS_MODE": "fixture",
                "VERIFY_MAX_PRICE_CHECKS": "3",
            },
            clear=False,
        ), patch(
            "tools.attraction_verification.verify_official_prices",
            side_effect=fake_verify_official_prices,
        ), patch(
            "tools.attraction_verification.verify_mfa_prices",
            side_effect=AssertionError("MFA price path should not run in fixture overpass mode"),
        ):
            enriched, summary = enrich_places(
                places,
                start_date="2026-12-01",
                end_date="2026-12-02",
                overpass_payload=self.payload,
            )

        self.assertTrue(summary.get("overpass_batch"))
        self.assertEqual(summary.get("price_check_cap"), 3)
        self.assertEqual(summary.get("price_checks_attempted"), 3)
        self.assertEqual(len(fetch_calls), 3)
        self.assertTrue(enriched[0]["verification"]["hours_verified"])
        # Places beyond the price cap should be marked skipped, not scraped.
        skipped = [
            p
            for p in enriched
            if (p.get("verification") or {})
            .get("official_price_check", {})
            .get("status")
            == "skipped_price_cap"
        ]
        self.assertGreaterEqual(len(skipped), 2)


if __name__ == "__main__":
    unittest.main()
