import json
import os
import unittest
from datetime import timedelta
from unittest.mock import patch

from hbt_runtime import private_path
from test_hbt_nations import NOON, RIVERIA, HOSTIA, fixture, game
from wc_rehearsal import replay


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.fx = fixture(RIVERIA, HOSTIA)
        self.aliases = json.loads(private_path("names.json").read_bytes())["teams"]
        self.event = dict(game(self.aliases[HOSTIA][0], self.aliases[RIVERIA][0]),
                          read_utc=NOON.isoformat())

    def test_strict_offline_settlement(self):
        final = dict(self.fx, start_utc=NOON.replace(hour=17), home_goals=29, away_goals=29)
        with patch.dict(os.environ, HBT_WC_ISSUE="off"):
            report = replay([self.fx], [], self.aliases, {"nike-sk": [self.event]},
                            NOON, [final], NOON + timedelta(days=1))
            self.assertEqual(os.environ["HBT_WC_ISSUE"], "off")
        self.assertEqual((report["priced"], report["picks"], report["settled"]), (1, 1, 1))

    def test_no_guessing(self):
        for events in ([], [dict(self.event, home="unknown")], [self.event, self.event],
                       [dict(self.event, read_utc=(NOON + timedelta(minutes=1)).isoformat())],
                       [dict(self.event, marketCountry="CZ")]):
            self.assertEqual(replay([self.fx], [], self.aliases, {"nike-sk": events}, NOON)["picks"], 0)
        self.assertEqual(replay([self.fx], [], {}, {}, NOON)["missing_aliases"], 2)
