import json
import os
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import hbt_offer as o
import hbt_top_shadow as shadow
from test_hbt_offer import DAY, NOON, fixture, played, quote, season


class Trial(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, HBT_SHADOW_FLOOR="1.49")
        env.start()
        self.addCleanup(env.stop)
        self.rows = season()
        self.fx = [fixture(1, "t00", "t11")]
        self.production = o.empty()
        self.start = DAY + timedelta(hours=18)

    def run_at(self, now, fresh=(), results=(), quotes=()):
        before = json.dumps(self.production)
        shadow.record(self.root, self.rows, self.fx, fresh, now, self.production, results, quotes, ())
        self.assertEqual(before, json.dumps(self.production))
        return json.loads((self.root / "research/top-shadow.json").read_text())

    def test_retry_immutable_settle_and_summary(self):
        low = [quote(1, 1.3, 12, 6)]
        self.production, _ = o.offer(self.rows, self.fx, low, NOON)
        first = self.run_at(NOON, low)
        self.assertEqual(first["shadow"], [])
        self.assertEqual(len(first["control"]), 1)
        self.assertEqual(first, self.run_at(NOON, low))
        now = self.start - o.LEAD
        high = [quote(1, 1.49, 9, 3.2, at=now)]
        second = self.run_at(now, high)
        pick, = second["shadow"]
        self.assertEqual((pick["odds"], pick["bookmaker"]), (1.49, "b1"))
        self.assertEqual(second["control"], first["control"])
        self.assertEqual(second, self.run_at(now, high))
        close = [quote(1, 1.4, 10, 4, at=now + timedelta(minutes=5))]
        captured = self.run_at(self.start, quotes=close)
        self.assertEqual(captured["shadow"][0]["close"]["odds"], 1.4)
        results = played([], 1, "t00", "t11", 32, 30)
        done = self.run_at(self.start + timedelta(hours=3), results=results)
        self.assertNotIn("summary", done)
        self.assertEqual(done["shadow"][0]["result"], "win")
        final = self.run_at(NOON + shadow.WINDOW)
        self.assertEqual(final["summary"]["shadow"]["yield"], .49)
        self.assertEqual(final["summary"]["shadow"]["closes"], 1)
        self.assertEqual(final["summary"]["control"]["count"], 1)

    def test_late_and_unobserved(self):
        now = self.start - o.LEAD
        future = quote(1, 1.6, 9, 3, at=now + timedelta(seconds=1))
        early_book = dict(quote(1, 1.6, 9, 3, at=now), book_start_utc=(self.start - timedelta(seconds=1)).isoformat())
        self.assertFalse(self.run_at(now, [future, early_book])["shadow"])
        self.assertFalse(self.run_at(now + timedelta(seconds=1), [future])["shadow"])
        self.assertNotIn("yield", shadow.report([]))

    def test_bootstrap(self):
        result = shadow.report([dict(day=str(i), result="loss", profit=-1) for i in range(3)])
        self.assertEqual(result["yield_day_ci95"], [-1, -1])
        self.assertNotIn("clv", result)

    def test_cap_and_freeze(self):
        self.fx = [fixture(i, "t00", "t11") for i in range(o.TOP_MAX + 3)]
        batch = [quote(i, 1.6, 9, 3) for i in range(len(self.fx))]
        seen = self.run_at(NOON, batch)
        self.assertEqual(len(seen["shadow"]), o.TOP_MAX)
        later = NOON + timedelta(minutes=5)
        again = self.run_at(later, [quote(i, 1.7, 9, 3, at=later) for i in range(len(self.fx))])
        self.assertEqual(seen["shadow"], again["shadow"])
        with patch.dict(os.environ, HBT_SHADOW_FLOOR="1.8"), self.assertRaises(ValueError):
            self.run_at(later)

    def test_daily_output_bytes_and_default_off(self):
        import hbt_daily as daily

        def run(mode):
            state = self.root / str(mode)
            daily.hdb_update.save(state / "scores.csv", [
                dict(r, start_utc=r["start_utc"].isoformat()) for r in self.rows])
            daily.save(state / "fixtures.json", self.fx)
            with patch.dict(os.environ), patch.object(daily.hbt_pulse, "collect",
                                                      return_value=([quote(1, 1.6, 9, 3)], {}, [], [])) as collect:
                if mode is None:
                    os.environ.pop("HBT_SHADOW", None)
                else:
                    os.environ["HBT_SHADOW"] = mode
                daily.run(state, {}, NOON, update=False)
                collect.assert_called_once()
            self.assertEqual((state / "research/top-shadow.json").exists(), mode == "on")
            return {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}

        default = run(None)
        self.assertEqual(default, run("off"))
        self.assertEqual(default, run("on"))
