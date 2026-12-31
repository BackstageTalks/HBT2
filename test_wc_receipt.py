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
