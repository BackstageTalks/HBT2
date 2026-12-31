from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest
from unittest import mock

import hbt_model as v1
import hbt_nations as n
import hbt_offer
import hbt_pulse

NOON = datetime(2027, 1, 15, 11, tzinfo=timezone.utc)
L = n.LEAGUE + ":"
HOSTIA, RIVERIA, NORDELIA, PLAINLAND = L + "fixture-host", L + "fixture-river", L + "fixture-north", L + "fixture-plain"


def fixture(home, away, i=1):
    return dict(event_id=f"hh:wc{i}", league=n.LEAGUE, start_utc="2027-01-15T17:00:00+00:00", home_team_id=home, away_team_id=away, phase="Final")


def game(home, away, start="2027-01-15T19:30:00Z", league="MS 2027", odds=(1.25, 13, 5.5)):
    sel = [dict(canonicalOutcome=k, odds=o, isActive=True) for k, o in zip(("HOME", "DRAW", "AWAY"), odds)]
    ou = [dict(canonicalOutcome=k, odds=1.9, isActive=True) for k in ("OVER", "UNDER")]
    return dict(league=league, home=home, away=away, live=False, startTime=start, updatedAt=NOON.isoformat(), markets=[
        dict(canonicalMarket="MATCH_RESULT", period="FULL_TIME", isActive=True, selections=sel),
        dict(canonicalMarket="OVER_UNDER", period="FULL_TIME", line=60.5, isActive=True, selections=ou)])


class Nations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.teams = n.history()
        names = json.loads(Path("fixtures/names.json").read_text(encoding="utf-8"))["teams"]
        cls.teams = {k: dict(t, aliases=sorted({*t["aliases"], *names.get(k, [])})) for k, t in cls.teams.items()}
        cls.model = n.Model().fit(cls.rows, NOON)

    def parse(self, games, fixtures, book="nike-sk"):
        return hbt_pulse.parse(book, games, fixtures, self.teams, NOON)[0]

    def test_only_the_host_is_at_home(self):
        m = lambda a, b: self.model.predict(a, b)["margin"]
        self.assertAlmostEqual(m(NORDELIA, PLAINLAND), -m(PLAINLAND, NORDELIA), 6)
        self.assertAlmostEqual(m(HOSTIA, RIVERIA), -m(RIVERIA, HOSTIA), 6)
        plain = v1.Model.predict(self.model, HOSTIA, RIVERIA, 0)["margin"]
        self.assertTrue(0.5 < m(HOSTIA, RIVERIA) - plain < 4)

    def test_club_model_is_unchanged(self):
        rows = [dict(r) for r in self.rows[-300:]]
        for r in rows:
            r.pop("at")
        a = v1.Model().fit(rows, NOON).predict(NORDELIA, PLAINLAND)
        b = v1.Model().fit([dict(r, at=1) for r in rows], NOON).predict(NORDELIA, PLAINLAND)
        self.assertEqual(a, b)

    def test_slovak_names_hour_and_order(self):
        fx = [fixture(RIVERIA, HOSTIA), fixture(NORDELIA, PLAINLAND, 2)]
        q = self.parse([game("Hostzia", "Riverria"), game("Nordellia", "Plainland", "2027-01-15T17:00:00Z")], fx)
        self.assertEqual([(x["event_id"], x["1x2"]["home"], x["1x2"]["away"]) for x in q], [("hh:wc1", 5.5, 1.25), ("hh:wc2", 1.25, 5.5)])
        fixtures, quotes = n.retime(fx, q)
        self.assertEqual([f["start_utc"][11:16] for f in fixtures], ["19:30", "17:00"])
        self.assertEqual([x["start_utc"][11:16] for x in quotes], ["19:30", "17:00"])

    def test_other_competitions_and_days_do_not_match(self):
        fx = [fixture(NORDELIA, PLAINLAND)]
        for bad in (dict(league="MS U21"), dict(league="MS 2027 ženy"), dict(league="Priateľské zápasy"), dict(start="2027-01-16T17:00:00Z")):
            self.assertEqual(self.parse([game("Nordellia", "Plainland", **bad)], fx), [], bad)
        self.assertEqual(self.parse([game("Nordellia Ž", "Plainland Ž")], fx, "tipsport"), [])

    def test_bookmakers_that_disagree_on_the_start_give_no_price(self):
        q = [dict(event_id="hh:wc1", start_utc="x", book_start_utc=f"2027-01-15T{h}:00:00+00:00") for h in (17, 19)]
        self.assertEqual(n.retime([fixture(NORDELIA, PLAINLAND)], q)[1], [])

    @mock.patch.dict("os.environ", HBT_WC_ISSUE="on")
    def test_offer_has_top_and_no_goals(self):
        fixtures = n.join([], [fixture(RIVERIA, HOSTIA), dict(fixture(NORDELIA, PLAINLAND, 3), start_utc="2026-05-01T17:00:00+00:00")])[1]
        self.assertEqual(len(fixtures), 1)
        fixtures, quotes = n.retime(fixtures, self.parse([game("Hostzia", "Riverria")], fixtures))
        ledger, report = hbt_offer.offer(self.rows, fixtures, quotes, NOON)
        self.assertEqual(report["picks_today"], {"TOP": 1, "GOALS": 0})
        self.assertEqual((ledger["picks"][0]["side"], ledger["picks"][0]["odds"], ledger["forecasts"][0]["goals"]), ("away", 1.25, None))

    def test_feed_rows_join_the_history_once(self):
        old, new = (dict(self.rows[-1], event_id=i, start_utc=t) for i, t in (("a", n.FIRST - timedelta(days=1)), ("b", n.FIRST + timedelta(days=4))))
        club = dict(old, event_id="c", league="de-hbl")
        self.assertEqual([r["event_id"] for r in n.join([old, new, club], [])[0]], ["b", "c"])


if __name__ == "__main__":
    unittest.main()
