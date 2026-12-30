import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import hbt_replay as r


class ReplayTest(unittest.TestCase):
    def test_clusters(self):
        self.assertEqual(r.paired({'a': [-1, -3]}), (-2, -2))
        with self.assertRaises(ValueError):
            r.paired({})

    def test_draw(self):
        s = r.score(dict(home=.2, draw=.5, away=.3), 'draw', -2)
        self.assertAlmostEqual(s[1], .38)
        self.assertEqual(s[2:], (.5, 1, 2, -2))

    @patch.object(r, 'MIN_HISTORY', 1)
    @patch.object(r, 'MIN_GAMES', 1)
    def test_midnight(self):
        rows = [dict(start_utc=datetime(2000, 1, d, tzinfo=timezone.utc),
                     league='x', home_team_id='a', away_team_id='b',
                     home_goals=20, away_goals=20) for d in (1, 2, 2, 3)]
        day = date(2000, 1, 2)
        out = list(r.replay(rows, day, day, lambda h, *args: len(h['x'])))
        self.assertEqual([x for _, _, x in out], [1, 1])
