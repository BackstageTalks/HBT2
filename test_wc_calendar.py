"""Synthetic daily pages only. No provider, production data or state."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import hbt_feed as feed


class WorldCalendar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime(2027, 1, 13, 7, tzinfo=timezone.utc)
        self.ids = {code: i for i, (_, _, code) in enumerate(feed.LEAGUES, 1)}
        self.index = {"ids": self.ids, "seasons": {
            f"{code}-{year}": {"read": self.now.isoformat(), "matches": 0}
            for code in self.ids for year in (2025, 2026)}}
        (self.root / "index.json").write_text(json.dumps(self.index), encoding="utf-8")

    def match(self, season=2027, league="wc-men", number=1, final=False):
        return {"id": number, "date": "2027-01-13T18:00:00Z",
                "league": {"id": self.ids.get(league, -1), "season": season},
                "homeTeam": {"id": 11, "name": "Synthetic A"},
                "awayTeam": {"id": 22, "name": "Synthetic B"},
                "state": ({"description": "Finished", "score": {"current": "29-27"}}
                          if final else {"description": "Not started"})}

    def refresh(self, *items):
        def page(path, key, opener, **query):
            self.assertEqual(path, "/matches")
            data = list(items) if query["date"] == "2027-01-13" else []
            return {"data": data, "pagination": {"totalCount": len(data)}}, 90

        with patch.object(feed, "ask", side_effect=page):
            result = feed.run(self.root, "offline", self.now, pause=lambda _: None)
        self.assertIsNone(result["problem"])
        self.assertEqual(result["requests"], 2)
        self.assertEqual(json.loads((self.root / "index.json").read_text(encoding="utf-8")), self.index)

    def test_calendar_season_survives_repeat_and_yesterday_settlement(self):
        for season in (2027, "2027"):
            self.refresh(self.match(season))
            self.assertEqual([f["event_id"] for f in feed.load(self.root, self.now)[1]], ["hh:1"])
        self.now += timedelta(days=1)
        self.refresh(self.match(final=True))
        settlement = []
        rows, fixtures, _, _ = feed.load(self.root, self.now, settlement)
        self.assertEqual(fixtures, [])
        self.assertEqual(rows, settlement)
        self.assertEqual([(r["event_id"], r["home_goals"], r["away_goals"]) for r in rows],
                         [("hh:1", 29, 27)])

    def test_old_season_still_works_and_other_unindexed_rows_stay_out(self):
        self.refresh(self.match(2026), self.match(2027, "no-eliteserien", 2),
                     self.match(2027, "unknown", 3), self.match(2028, number=4),
                     self.match(None, number=5), self.match("2027/01", number=6))
        self.assertEqual([p.name for p in self.root.glob("*.csv")], ["wc-men-2026.csv"])
        self.assertEqual([f["event_id"] for f in feed.load(self.root, self.now)[1]], ["hh:1"])
