import random
import unittest
from datetime import datetime, timedelta, timezone

import hbt_model as v1
import hbt_model_eval

T0 = datetime(2025, 9, 1, tzinfo=timezone.utc)


def season(seed=7, n=12):
    """Synthetic double round robin with known strength: team 0 best."""
    rng, rows = random.Random(seed), []
    pairs = [(h, a) for h in range(n) for a in range(n) if h != a]
    rng.shuffle(pairs)
    for i, (h, a) in enumerate(pairs):
        margin = round(1.5 + (a - h) * 0.8 + rng.gauss(0, 5))
        total = round(60 + rng.gauss(0, 6))
        home = (total + margin) // 2
        rows.append(dict(event_id=str(i), league="demo", start_utc=T0 + timedelta(days=i // 6, hours=18),
                         home_team_id=f"t{h:02}", away_team_id=f"t{a:02}",
                         home_goals=home, away_goals=home - margin))
    return rows


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.rows = season()
        self.model = v1.Model().fit(self.rows, T0 + timedelta(days=60))

    def test_probabilities_sum_to_one(self):
        p = self.model.predict("t00", "t11")
        self.assertAlmostEqual(sum(v1.outcomes(p).values()), 1)
        for line in (60, 60.5):
            self.assertAlmostEqual(sum(v1.totals(p, line).values()), 1)
        self.assertGreater(v1.totals(p, 60)["push"], 0)
        self.assertEqual(v1.totals(p, 60.5)["push"], 0)

    def test_recovers_strength_and_noise(self):
        self.assertGreater(v1.outcomes(self.model.predict("t00", "t11"))["home"], 0.85)
        self.assertLess(v1.outcomes(self.model.predict("t11", "t00"))["home"], 0.25)
        self.assertAlmostEqual(self.model.margin.var ** 0.5, 5, delta=1)

    def test_unknown_team_is_average_and_less_certain(self):
        new, known = self.model.predict("new", "t05"), self.model.predict("t06", "t05")
        self.assertGreater(new["margin_sd"], known["margin_sd"])
        self.assertEqual(new["games"], 0)

    def test_draw_factor_only_moves_mass_to_the_draw(self):
        p = self.model.predict("t05", "t06")
        raw, used = v1.outcomes(p, 1), v1.outcomes(p)
        self.assertGreater(used["draw"], raw["draw"])
        self.assertAlmostEqual(used["home"] / used["away"], raw["home"] / raw["away"])

    def test_newcomer_is_expected_to_be_weaker(self):
        last = [dict(r, event_id="old" + r["event_id"], start_utc=r["start_utc"] - timedelta(days=365)) for r in self.rows]
        rows = last + [dict(r, home_team_id=r["home_team_id"].replace("t05", "new"), away_team_id=r["away_team_id"].replace("t05", "new"))
                       for r in self.rows[:6]]
        model = v1.Model().fit(rows, T0 + timedelta(days=30))
        average, unseen = model.predict("t06", "t07")["margin"], model.predict("t06", "promoted")
        self.assertGreater(unseen["margin"], average)
        self.assertEqual(unseen["games"], 0)
        self.assertEqual(model.margin.prior("new"), v1.Config.newcomer)
        self.assertEqual(model.margin.prior("t05"), (0.0, v1.Config.prior_margin))
        # Without last season nobody can be called a newcomer.
        self.assertEqual(self.model.margin.prior("promoted"), (0.0, v1.Config.prior_margin))

    def test_heavy_defeat_counts_less_and_uneven_match_has_more_goals(self):
        def after(goals):
            extra = dict(self.rows[0], event_id="x", home_team_id="t05", away_team_id="t06", home_goals=20 + goals, away_goals=20)
            return v1.Model().fit(self.rows + [extra], T0 + timedelta(days=60)).predict("t05", "t06")["margin"]
        self.assertLess(after(22) - after(12), 0.6 * (after(12) - after(2)))
        class Flat(v1.Config):
            uneven = (0.0, 0.0)
        flat = v1.Model(Flat).fit(self.rows, T0 + timedelta(days=60)).predict("t00", "t11")
        self.assertGreater(self.model.predict("t00", "t11")["total"], flat["total"])

    def test_results_older_than_max_age_are_ignored(self):
        old = [dict(r, start_utc=r["start_utc"] - timedelta(days=900), home_goals=1) for r in self.rows]
        again = v1.Model().fit(old + self.rows, T0 + timedelta(days=60))
        self.assertEqual(again.predict("t00", "t11"), self.model.predict("t00", "t11"))

    def test_refuses_future_rows(self):
        with self.assertRaises(ValueError):
            v1.Model().fit(self.rows, self.rows[-1]["start_utc"])

    def test_same_day_and_later_results_cannot_change_a_forecast(self):
        day = self.rows[60]["start_utc"].date()
        changed = [dict(r, home_goals=1, away_goals=90) if r["start_utc"].date() >= day else r for r in self.rows]
        a, b = (next(r for r in hbt_model_eval.replay(x) if r["day"] == day) for x in (self.rows, changed))
        self.assertEqual(a["v1"], b["v1"])

    def test_report_runs(self):
        r = hbt_model_eval.report(self.rows)
        self.assertEqual(r["poisson"]["matches"], r["v1"]["matches"])
        self.assertIsNone(r["yield"])


if __name__ == "__main__":
    unittest.main()
