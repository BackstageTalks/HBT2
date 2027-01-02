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

    def test_prediction_only_does_not_reprice_or_count_nations(self):
        from hbt_quality import winner_coverage
        f = dict(event_id="X", league="l", day="2030-01-01", result="home",
                 start_utc="2030-01-01T12:00:00+00:00",issued_utc="2030-01-01T08:00:00+00:00",
                 model=dict(home=.75,draw=.1,away=.15))
        other = dict(f, model=dict(home=.9,draw=.05,away=.05),issued_utc="2030-01-01T09:00:00+00:00")
        r = winner_coverage(dict(forecasts=[other,f,dict(f,event_id="Y",league="wc")],picks=[]),"wc")
        self.assertEqual(r["p70"]["additional_days"],1)
        self.assertEqual(r["p70"]["wins"],1)
        self.assertEqual(r["p70"]["unpriced"],1)
        self.assertEqual(r["p80"]["settled"],0)

    def test_one_gap_pick_survives_later_batch(self):
        from hbt_quality import winner_coverage
        def fixture_row(key, chance, hour, result):
            return dict(event_id=key, league="l", day="2030-01-01", result=result,
                        start_utc="2030-01-01T12:00:00+00:00",
                        issued_utc=f"2030-01-01T{hour}:00:00+00:00",
                        model=dict(home=chance,draw=.1,away=.9-chance))
        a = [fixture_row("a",.61,"08","home"), fixture_row("b",.65,"08","away"),
             fixture_row("c",.69,"09","home"), fixture_row("d",.8,"10","home")]
        def run(rows):
            return winner_coverage(dict(forecasts=rows,picks=[]),"wc")["p70_first_gap"]
        self.assertEqual(run(a),run(a[::-1]))
        self.assertEqual(run(a)["settled"],2)
        self.assertEqual(run(a)["wins"],1)
        self.assertEqual(run([fixture_row("x",.59,"08","home")])["issued"],0)
