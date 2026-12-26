import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import hbt


class ResearchTest(unittest.TestCase):
    def setUp(self):
        self.rows = hbt.scores(hbt.FIXTURES / "scores.csv")
        self.e = hbt.event(json.loads((hbt.FIXTURES / "event.json").read_text()))
        self.q = json.loads((hbt.FIXTURES / "quotes.json").read_text())
        self.as_of = hbt.utc("2025-01-08T17:00:00Z")

    def dry(self, rows=None):
        return hbt.dry_run(self.rows if rows is None else rows, self.e, self.q, self.as_of, True)

    def test_draw_probability_and_integer_push(self):
        p = self.dry()
        self.assertGreater(p["shadow"]["1x2"]["probabilities"]["draw"], 0)
        self.assertAlmostEqual(sum(p["shadow"]["1x2"]["probabilities"].values()), 1)
        total = p["shadow"]["total"]["probabilities"]
        self.assertGreater(total["push"], 0)
        self.assertAlmostEqual(sum(total.values()), 1)
        self.assertEqual(hbt.totals(30, 30, 60.5)["push"], 0)
        self.assertEqual(p["entries"], [])
        self.assertFalse(p["published"])
        self.assertTrue(p["offline_only"])

    def test_causal_with_same_day_and_future_results(self):
        a = self.dry()
        added = []
        for id_, dt in [("same", "2025-01-08T09:00:00Z"), ("future", "2025-01-10T09:00:00Z")]:
            added.append(dict(self.rows[0], event_id=id_, start_utc=hbt.utc(dt),
                              home_goals=6, away_goals=90))
        self.assertEqual(a, self.dry(self.rows + added))

    def test_evaluation_predicts_all_same_day_before_update(self):
        instances = []
        class Observe(hbt.Baseline):
            def predict(self, e):
                instances.append(("predict", e["event_id"]))
                return super().predict(e)
            def update_day(self, rows):
                instances.extend(("update", e["event_id"]) for e in rows)
                return super().update_day(rows)
        same = dict(self.rows[4], event_id="same")
        with patch.object(hbt, "Baseline", Observe):
            hbt.evaluate(self.rows + [same], date(2025, 1, 5))
        self.assertLess(instances.index(("predict", "same")), instances.index(("update", "D005")))

    def test_draw_appears_in_holdout(self):
        result = hbt.evaluate(self.rows, date(2025, 1, 5))
        self.assertEqual(result["eligible_matches"], 3)
        self.assertEqual(result["test_draws"], 1)
        self.assertGreaterEqual(result["goals_mae"], 0)
        self.assertIsNone(result["yield"])

    def test_two_way_is_not_1x2(self):
        del self.q["1x2"]["draw"]
        self.assertNotIn("1x2", self.dry()["shadow"])
        self.assertIn("total", self.dry()["shadow"])

    def test_missing_total_side_and_invalid_price(self):
        del self.q["total"]["under"]
        self.q["1x2"]["home"] = 1.0
        self.assertEqual(self.dry()["shadow"], {})
        self.assertEqual(self.dry()["entries"], [])

    def test_stale_lookahead_and_scope_mismatch(self):
        for observed in ("2025-01-08T14:00:00Z", "2025-01-08T17:10:00Z"):
            self.q["observed_utc"] = observed
            self.assertEqual(self.dry()["status"], "stale_or_not_prematch")
        self.q["settlement"] = "includes_extra_time"
        self.assertEqual(self.dry()["status"], "identity_or_scope_mismatch")

    def test_invalid_or_duplicate_score(self):
        fixture = (hbt.FIXTURES / "scores.csv").read_text()
        with tempfile.TemporaryDirectory() as work:
            p = Path(work) / "scores.csv"
            p.write_text(fixture + fixture.splitlines()[1] + "\n")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                hbt.scores(p)
            p.write_text(fixture.replace(",32,28", ",-32,28"))
            with self.assertRaisesRegex(ValueError, "goal"):
                hbt.scores(p)


if __name__ == "__main__":
    unittest.main()
