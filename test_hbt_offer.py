import json
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

import hbt
import hbt_offer as o
from test_hbt_model import T0, season

DAY = T0 + timedelta(days=30)
NOON = DAY + timedelta(hours=12)


def fixture(i, h, a, **more):
    return dict(dict(event_id=f"f{i}", league="demo", start_utc=(DAY + timedelta(hours=18)).isoformat(),
                     home_team_id=h, away_team_id=a, phase="regular"), **more)


def quote(i, home, draw, away, book="b1", at=NOON, total=None):
    q = {"event_id": f"f{i}", "start_utc": (DAY + timedelta(hours=18)).isoformat(), "settlement": "regular_time",
         "bookmaker": book, "observed_utc": at.isoformat(), "1x2": {"home": home, "draw": draw, "away": away}}
    return dict(q, total=total) if total else q


def played(rows, i, h, a, hg, ag, start=None):
    return rows + [dict(event_id=f"f{i}", league="demo", start_utc=start or DAY + timedelta(hours=18),
                        home_team_id=h, away_team_id=a, home_goals=hg, away_goals=ag)]


class OfferTest(unittest.TestCase):
    def setUp(self):
        self.rows = season()

    def test_sections_and_no_change_on_second_run(self):
        fx = [fixture(1, "t00", "t11"), fixture(2, "t01", "t05")]
        qs = [quote(1, 1.3, 12, 6), quote(2, 6.0, 9, 1.3, total={"line": 60.5, "over": 1.9, "under": 1.9})]
        a, _ = o.offer(self.rows, fx, qs, NOON)
        self.assertEqual({(p["event_id"], p["section"], p["side"]) for p in a["picks"]},
                         {("f1", "TOP", "home"), ("f2", "GOALS", "over")})
        self.assertFalse(a["published"])
        b, _ = o.offer(self.rows, fx, [quote(1, 3, 9, 1.5), quote(2, 1.1, 15, 9)], NOON, a)
        self.assertEqual(a, b)

    def test_no_pick_without_a_price_and_top_added_when_it_arrives(self):
        fx = [fixture(1, "t00", "t11")]
        a, _ = o.offer(self.rows, fx, [], NOON)
        self.assertEqual((len(a["forecasts"]), a["picks"]), (1, []))
        self.assertEqual(o.offer(self.rows, fx, [], NOON, a)[0], a)
        b, _ = o.offer(self.rows, fx, [quote(1, 1.3, 12, 6)], NOON, a)
        self.assertEqual([(p["section"], p["odds"], p["bookmaker"]) for p in b["picks"]], [("TOP", 1.3, "b1")])

    def test_top_needs_certainty_price_and_value(self):
        f = {k: "x" for k in ("event_id", "league", "start_utc", "home_team_id", "away_team_id", "day", "issued_utc", "basis")}
        def top(p, model, odds, side="home"):
            whole = {s: .1 for s in o.SIDES}
            board = {"odds": dict.fromkeys(o.SIDES, odds), "bookmaker": dict.fromkeys(o.SIDES, "Niké")}
            return o.candidates(dict(f, probability={**whole, side: p}, model={**whole, side: model}, market=board, goals=None))
        self.assertEqual(len(top(.60, .80, 1.25)), 1)
        for bad in ((.59, .80, 1.25), (.70, .90, 1.19), (.70, .79, 1.25), (.70, .80, 1.25, "draw")):
            self.assertEqual(top(*bad), [], bad)

    def test_exclusions(self):
        fx = [fixture(1, "t00", "new"), fixture(2, "t00", "t11", phase="playoff"),
              fixture(3, "t00", "t11", start_utc=(NOON - timedelta(minutes=1)).isoformat()),
              fixture(4, "t00", "t11", start_utc=(DAY + timedelta(days=1)).isoformat()),
              fixture(5, "t00", "t11", league="other")]
        ledger, r = o.offer(self.rows, fx, [], NOON)
        self.assertEqual(ledger["forecasts"], [])
        self.assertEqual(r["skipped"], {"team_with_few_games": 1, "not_regular_season": 1, "started_or_played": 1,
                                        "another_day": 1, "no_league_history": 1})

    def test_same_day_results_are_not_used(self):
        fx = [fixture(1, "t00", "t11")]
        early = played(self.rows, 9, "t00", "t11", 1, 90, DAY + timedelta(hours=9))
        self.assertEqual(o.offer(self.rows, fx, [], NOON)[0], o.offer(early, fx, [], NOON)[0])

    def test_goals_meet_the_market_halfway_and_skip_a_large_gap(self):
        def goals(line, over=1.9, under=1.9):
            a, _ = o.offer(self.rows, [fixture(2, "t01", "t05")], [quote(2, 6.0, 9, 1.3, total={"line": line, "over": over, "under": under})], NOON)
            return a["forecasts"][0], [p for p in a["picks"] if p["section"] == "GOALS"]
        f, picks = goals(60.5)
        self.assertEqual((len(picks), picks[0]["side"]), (1, "over"))
        self.assertAlmostEqual(f["goals_gap"], f["total"] - 60.5)
        self.assertLess(picks[0]["probability"], .60)
        self.assertEqual(goals(57.5)[1], [])                    # the bookmakers know more
        self.assertEqual(goals(60.5, 1.7, 2.1)[1], [])          # the price already says over

    def test_daily_limit_holds_across_runs(self):
        pairs = [(h, a) for h in (0, 1) for a in (6, 7, 8, 9, 10, 11)]
        fx = [fixture(i, f"t{h:02}", f"t{a:02}") for i, (h, a) in enumerate(pairs)]
        qs = [quote(i, 1.6, 9, 2.6) for i in range(12)]
        a, _ = o.offer(self.rows, fx[:4], qs, NOON)
        self.assertEqual(sum(p["section"] == "TOP" for p in a["picks"]), 4)
        _, r = o.offer(self.rows, fx, qs, NOON, a)
        self.assertEqual(r["picks_today"]["TOP"], o.TOP_MAX)

    def test_market_uses_real_middle_price_and_ignores_old_quotes(self):
        e = hbt.event(fixture(1, "t00", "t11"))
        qs = [quote(1, 1.5, 9, 3.2, "a"), quote(1, 1.6, 9, 3.0, "b"), quote(1, 9, 9, 1.2, "c", NOON - timedelta(hours=3)),
              quote(1, 5.0, 9, 9.0, "arbitrage")]
        w, g = o.market(e, qs, NOON)
        self.assertEqual((w["books"], w["odds"]["home"], w["bookmaker"]["home"], g), (2, 1.5, "a", None))
        self.assertAlmostEqual(sum(w["p"].values()), 1)

    def test_settlement(self):
        fx = [fixture(1, "t00", "t11"), fixture(2, "t01", "t05")]
        a, _ = o.offer(self.rows, fx, [quote(1, 1.3, 12, 6), quote(2, 6.0, 9, 1.3, total={"line": 60.5, "over": 1.9, "under": 1.9})], NOON)
        rows = played(played(self.rows, 1, "t00", "t11", 30, 30), 2, "t01", "t05", 31, 30)
        closing = [quote(2, 6.0, 9, 1.3, at=DAY + timedelta(hours=17.5), total={"line": 60.5, "over": 1.6, "under": 2.3})]
        b, r = o.settle(rows, a, DAY + timedelta(days=1), closing)
        got = {p["section"]: p for p in b["picks"]}
        self.assertEqual((got["TOP"]["result"], got["GOALS"]["result"]), ("loss", "win"))
        self.assertEqual((got["TOP"]["profit"], got["TOP"]["clv_missing"]), (-1, "no_closing_price"))
        self.assertAlmostEqual(got["GOALS"]["profit"], .9)
        self.assertGreater(got["GOALS"]["clv"], 0)
        self.assertEqual(r["priced_matches"], 2)
        self.assertEqual(o.settle(rows, b, DAY + timedelta(days=2))[0], b)
        fixed = [dict(x, home_goals=33) if x["event_id"] == "f1" else x for x in rows]
        self.assertEqual(o.settle(fixed, b, DAY + timedelta(days=20))[0], b)       # too late to correct
        c, r = o.settle(fixed, b, DAY + timedelta(days=2))
        old, new = (next(p for p in x["picks"] if p["section"] == "TOP") for x in (b, c))
        self.assertEqual((new["result"], new["score"], new["corrected"][0]["result"]), ("win", [33, 30], "loss"))
        self.assertAlmostEqual(new["profit"], old["odds"] - 1)
        self.assertEqual({k: old[k] for k in ("odds", "probability", "issued_utc", "clv_missing")}, {k: new[k] for k in ("odds", "probability", "issued_utc", "clv_missing")})
        self.assertEqual((r["sections"]["TOP"]["settled"], r["sections"]["TOP"]["wins"]), (1, 1))
        self.assertEqual(o.settle(fixed, c, DAY + timedelta(days=3))[0], c)

    def test_no_new_pick_just_before_the_start(self):
        fx = [fixture(1, "t00", "t11")]
        top = lambda minutes, **q: o.offer(self.rows, fx, [dict(quote(1, 1.3, 12, 6, at=DAY + timedelta(hours=17)), **q)], DAY + timedelta(hours=18, minutes=-minutes))[1]["picks_today"]["TOP"]
        self.assertEqual((top(11), top(10), top(-1)), (1, 0, 0))
        self.assertEqual(top(40, book_start_utc=(DAY + timedelta(hours=17, minutes=30)).isoformat()), 0)   # started for the bookmaker

    def test_moved_match_with_the_same_score(self):
        a, _ = o.offer(self.rows, [fixture(1, "t00", "t11")], [quote(1, 1.3, 12, 6)], NOON)
        start, now = DAY + timedelta(hours=18), DAY + timedelta(days=4)
        result = lambda ledger, moved: o.settle(played(self.rows, 1, "t00", "t11", 33, 20, start + timedelta(hours=moved)), ledger, now)[0]
        one = result(a, 0); two = result(one, 37); three = result(two, 0)
        self.assertEqual([x["picks"][0]["result"] for x in (one, two, three)], ["win", "void", "win"])
        self.assertNotIn("profit", two["picks"][0])

    def test_no_pick_on_little_history_or_a_broken_quote(self):
        fx, q = [fixture(1, "t00", "t11")], [quote(1, 1.3, 12, 6)]
        self.assertEqual(o.offer(self.rows[-100:], fx, q, NOON)[1]["picks_today"]["TOP"], 0)
        self.assertEqual(o.offer(self.rows, fx, [{"event_id": "other"}] + q, NOON)[1]["picks_today"]["TOP"], 1)

    def test_match_without_a_result_ends_as_void(self):
        a, _ = o.offer(self.rows, [fixture(1, "t00", "t11")], [quote(1, 1.3, 12, 6)], NOON)
        b, r = o.settle(self.rows, a, DAY + timedelta(days=15))
        self.assertEqual((b["picks"][0]["result"], r["late"]), ("void", []))

    def test_missing_result_alarms_and_moved_match_is_void(self):
        a, _ = o.offer(self.rows, [fixture(1, "t00", "t11")], [quote(1, 1.3, 12, 6)], NOON)
        self.assertFalse(o.settle(self.rows, a, DAY + timedelta(days=2))[1]["alarm"])
        self.assertEqual(o.settle(self.rows, a, DAY + timedelta(days=4))[1]["late"], ["f1"])
        moved = played(self.rows, 1, "t00", "t11", 40, 20, DAY + timedelta(days=10))
        b, r = o.settle(moved, a, DAY + timedelta(days=11))
        self.assertEqual(b["picks"][0]["result"], "void")
        self.assertEqual(r["sections"]["TOP"]["settled"], 0)

    def test_called_off_match_is_void(self):
        a, _ = o.offer(self.rows, [fixture(1, "t00", "t11")], [quote(1, 1.3, 12, 6)], NOON)
        b, r = o.settle(self.rows, a, DAY + timedelta(days=4), off={"f1"})
        self.assertEqual(({x["result"] for x in b["picks"] + b["forecasts"]}, r["late"]), ({"void"}, []))

    def test_result_of_other_teams_stops(self):
        a, _ = o.offer(self.rows, [fixture(1, "t00", "t11")], [quote(1, 1.3, 12, 6)], NOON)
        with self.assertRaises(ValueError):
            o.settle(played(self.rows, 1, "t11", "t00", 1, 2), a, DAY + timedelta(days=1))

    def test_save_is_complete_json(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ledger.json"
            o.save(p, o.empty())
            self.assertEqual(json.loads(p.read_text()), o.empty())
            self.assertEqual([x.name for x in Path(d).iterdir()], ["ledger.json"])


class Pool(unittest.TestCase):
    def test_two_equal_opinions_are_a_little_surer_and_sum_to_one(self):
        p = {"home": .7, "draw": .1, "away": .2}
        q = o.pool(p, p)
        self.assertAlmostEqual(sum(q.values()), 1)
        self.assertGreater(q["home"], .7)
        self.assertLess(o.pool(p, {"home": .5, "draw": .1, "away": .4})["home"], q["home"])


if __name__ == "__main__":
    unittest.main()
