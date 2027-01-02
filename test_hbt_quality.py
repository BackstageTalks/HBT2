import unittest
from hbt_quality import audit, history_band
from test_hbt_offer import fixture, quote, NOON, season
import hbt_offer as offer


class Quality(unittest.TestCase):
    def test_new_receipt_and_no_repricing(self):
        fx = [fixture(1, "t00", "t11")]
        a, report = offer.offer(season(), fx, [quote(1, 1.3, 12, 6)], NOON)
        p = a["picks"][0]
        self.assertEqual(p["observed_utc"], NOON.isoformat())
        self.assertTrue(p["model_version"])
        self.assertEqual(p["selection_rule"], offer.VERSION)
        self.assertGreater(p["history_games"], 0)
        b, _ = offer.offer(season(), fx, [], NOON, a)
        self.assertEqual(a, b)
        f = dict(a["forecasts"][0], result="home")
        a["forecasts"] = [f, f]
        q = audit(a, dict(report, notes=[], look=["timeout"]), "demo")
        self.assertEqual(q["nations_paired"], 1)
        self.assertEqual(q["alerts"], ["source_or_settlement"])

    def test_empty_and_history(self):
        q = audit(offer.empty(), dict(day="x", notes=[], look=[], skipped={}, picks_today={}), "n")
        self.assertEqual(q["alerts"], ["zero_no_observed_slate"])
        self.assertEqual(list(map(history_band, [None, 4, 5, 15])), ["unknown", "1-4", "5-14", "15+"])
