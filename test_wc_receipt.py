"""Synthetic WC contracts, without a model fit or network access."""
import json
import unittest
from datetime import timedelta
from pathlib import Path

import hbt_nations as nations
import hbt_offer as offer
import hbt_pulse as pulse
from test_hbt_nations import NOON, RIVERIA, HOSTIA, NORDELIA, fixture, game


class WorldCupReceipt(unittest.TestCase):
    def setUp(self):
        _, teams = nations.history()
        names = json.loads(Path("fixtures/names.json").read_text(encoding="utf-8"))["teams"]
        for key, team in teams.items():
            team["aliases"] = sorted(set(team["aliases"] + names.get(key, [])))
        fx = nations.join([], [fixture(RIVERIA, HOSTIA)])[1]
        quotes = pulse.parse("nike-sk", [game("Hostzia", "Riverria")], fx, teams, NOON)[0]
        fixtures, prices = nations.retime(fx, quotes)
        self.assertEqual(len(prices), 1)
        self.assertEqual(prices[0]["start_utc"], fixtures[0]["start_utc"])
        self.assertEqual(prices[0]["1x2"]["away"], 1.25)
        pick = dict(fixtures[0], side="away", probability=0.76, section="TOP", odds=prices[0]["1x2"]["away"])
        self.issued = dict(version=offer.VERSION, picks=[pick], forecasts=[])
        self.final = dict(fx[0], start_utc=NOON.replace(hour=17), home_goals=29, away_goals=29)
        self.later = NOON + timedelta(days=1)

    def test_draw_then_repeated_settlement(self):
        once, _ = offer.settle([self.final], self.issued, self.later, verified_only=True)
        self.assertEqual(once["picks"][0]["result"], "loss")
        twice, _ = offer.settle([self.final], once, self.later + timedelta(hours=5), verified_only=True)
        self.assertEqual(once, twice)
        self.assertNotIn("result", self.issued["picks"][0])

    def test_postponement_cancellation_and_wrong_opponent(self):
        moved = dict(self.final, start_utc=self.later + timedelta(days=9))
        for results, off in [([moved], []), ([], [self.final["event_id"]])]:
            result, _ = offer.settle(results, self.issued, self.later + timedelta(days=10), off=off)
            self.assertEqual(result["picks"][0]["result"], "void")
        with self.assertRaises(ValueError):
            offer.settle([dict(self.final, home_team_id=NORDELIA)], self.issued, self.later, verified_only=True)

    def test_reservation_forecast_does_not_change_pace(self):
        day = NOON.date()
        self.assertFalse(pulse.low_headroom(day, 260, 15))
        self.assertTrue(pulse.low_headroom(day, 261, 15))
        self.assertFalse(pulse.low_headroom(day.replace(day=31), 500, 15))

    def test_host_orientation(self):
        for home, away, expected in [(RIVERIA, HOSTIA, -1), (HOSTIA, RIVERIA, 1), (NORDELIA, RIVERIA, 0)]:
            row = dict(self.final, home_team_id=home, away_team_id=away)
            self.assertEqual(nations.join([row], [])[0][0]["at"], expected)

    def test_daily_wc_switch_and_settlement(self):
        import os
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import hbt_daily as daily
        import hbt_display as display

        import hbt_feed as feed

        def store(final=False):
            match = dict(id=101, date="2027-01-15T17:00:00Z",
                         homeTeam=dict(id="fixture-river", name="Riverria"),
                         awayTeam=dict(id="fixture-host", name="Hostzia"),
                         state=(dict(description="Finished", score=dict(current="29-29"))
                                if final else dict(description="Not started")))
            feed.store(root / "feed" / "wc-men-2027.csv", {"101": feed.row(match)})

        def prices(book, *args):
            # Synthetic pages spend no calls. Keep collection, parsing and joins real.
            return ([game("Hostzia", "Riverria")] if book == "nike-sk" else []), 0, None

        with TemporaryDirectory() as folder, patch.object(pulse, "board", prices), patch.dict(
                os.environ, {pulse.KEY: "offline", "HBT_WC_CALENDAR": "off"}):
            root = Path(folder)
            (root / "feed").mkdir()
            store()
            from test_hbt_model import season
            daily.hdb_update.save(root / "scores.csv", [dict(r, start_utc=r["start_utc"].isoformat()) for r in season()])
            def run(now=NOON):
                daily.run(root, {}, now, update=False, odds=now == NOON)
                return daily.load(root / "ledger.json", {})
            os.environ.pop("HBT_WC_ISSUE", None)
            self.assertEqual(run()["picks"], [])
            os.environ["HBT_WC_ISSUE"] = "off"
            os.environ["HBT_WC_CALENDAR"] = "on"
            self.assertEqual(run()["forecasts"], [])
            os.environ["HBT_WC_ISSUE"] = "on"
            issued = run()
            self.assertEqual(len(issued["picks"]), 1)
            self.assertEqual(run(), issued)
            board = display.board(issued, daily.load(root / "teams.json", {}), NOON)
            self.assertTrue(board["cards"][display.CARDS["TOP"]])
            os.environ["HBT_WC_ISSUE"] = "off"
            store(final=True)
            final = run(self.later)
            self.assertEqual(final["picks"][0]["result"], "loss")
            self.assertEqual(run(self.later), final)

    def test_paced_collect_signals_only_real_monthly_risk(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        import hbt_daily as daily
        now = NOON.replace(year=2027, month=1, day=13)
        fixtures = [{"start_utc": (now + timedelta(hours=2)).isoformat()}]
        for spent, warn in ((215, False), (230, False), (231, True), (240, True),
                            (300, True), (480, True), (500, True)):
            with self.subTest(spent=spent), TemporaryDirectory() as folder:
                out = Path(folder) / "output"
                save, opener = Mock(), Mock()
                with patch.dict("os.environ", {pulse.KEY: "synthetic", "GITHUB_OUTPUT": str(out)}):
                    quotes, usage, notes, info = pulse.collect(
                        fixtures, {}, {"month": "2027-01", "month_calls": spent}, save, now, opener)
                    self.assertTrue(daily.signal_reserve(dict(info=info, notes=notes)))
                self.assertEqual(quotes, [])
                self.assertEqual(usage["month_calls"], spent)
                save.assert_not_called()
                opener.assert_not_called()
                self.assertEqual(out.read_text().splitlines() if out.exists() else [],
                                 ["low_reserve=true"] if warn else [])

    def test_only_public_reserve_bit_leaves_daily(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import hbt_daily as daily
        with TemporaryDirectory() as folder:
            out = Path(folder) / "output"
            with patch.dict("os.environ", GITHUB_OUTPUT=str(out)):
                self.assertTrue(daily.signal_reserve(dict(info=["private"], notes=[])))
                self.assertFalse(out.exists())
                paced = "prices: the share of the month for today is used, no request sent"
                self.assertTrue(daily.signal_reserve(dict(info=[paced], notes=[])))
                self.assertFalse(out.exists())
                for msg in ("prices: insufficient monthly headroom for one full reservation per remaining day",
                            "prices: monthly limit, no request sent"):
                    self.assertTrue(daily.signal_reserve(dict(info=["private"], notes=[msg])))
                self.assertEqual(out.read_text().splitlines(), ["low_reserve=true"] * 2)
            workflow = Path(".github/workflows/daily.yml").read_text(encoding="utf-8")
            self.assertIn("steps.run.outputs.low_reserve == 'true'", workflow)
            self.assertIn("::warning::Handball", workflow)
