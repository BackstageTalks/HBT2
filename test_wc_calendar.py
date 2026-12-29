"""Synthetic daily pages only. No provider, production data or state."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import hbt_feed as feed


class WorldCalendar(unittest.TestCase):
    def setUp(self):
        switch = patch.dict(os.environ, {"HBT_WC_CALENDAR": "on"})
        switch.start()
        self.addCleanup(switch.stop)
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

    def test_unindexed_calendar_exception_requires_requested_utc_day(self):
        same_day_offset = self.match(2027, number=1)
        same_day_offset["date"] = "2027-01-14T00:30:00+01:00"  # Jan 13 UTC
        invalid = []
        for number, day in enumerate(("2027-01-20T18:00:00Z", "2027-01-13T23:30:00-01:00",
                                      "2027-01-13T18:00:00", "invalid", None), 2):
            event = self.match(2027, number=number)
            event["date"] = day
            invalid.append(event)
        indexed_other_day = self.match(2026, number=7)
        indexed_other_day["date"] = "2027-01-20T18:00:00Z"
        self.refresh(same_day_offset, *invalid, indexed_other_day)
        self.assertEqual(set(feed.read(self.root / "wc-men-2027.csv")), {"1"})
        self.assertEqual(set(feed.read(self.root / "wc-men-2026.csv")), {"7"})
        self.assertCountEqual([f["event_id"] for f in feed.load(self.root, self.now)[1]],
                              ["hh:1", "hh:7"])

    def test_calendar_switch_is_bound_to_daily_and_settlement_processes(self):
        workflows = Path(__file__).resolve().parent / ".github" / "workflows"
        for filename, step, module in (("daily.yml", "Run and reserve usage before requests", "hbt_daily"),
                                       ("settle.yml", "Settle verified final scores only", "hbt_settle")):
            with self.subTest(workflow=filename):
                source = (workflows / filename).read_text(encoding="utf-8")
                body = source.split(f"      - name: {step}\n", 1)[1].split("\n      - ", 1)[0]
                self.assertIn("          HBT_WC_CALENDAR: ${{ vars.HBT_WC_CALENDAR }}\n", body)
                self.assertIn(f"python3 -m {module} ", body)

    def test_both_changes_of_label_keep_one_verified_final_and_exact_id(self):
        self.refresh(self.match(2027), self.match(2026, number=2))
        self.now += timedelta(days=1)
        self.refresh(self.match(2026, final=True), self.match(2027, number=2, final=True))
        settlement = []
        results, pending, _, off = feed.load(self.root, self.now, settlement)
        self.assertEqual((pending, off), ([], set()))
        # Two exact provider IDs. Only one physical fixture enters model history.
        self.assertEqual(len(results), 1)
        self.assertCountEqual([(r["event_id"], r["home_goals"], r["away_goals"])
                               for r in settlement], [("hh:1", 29, 27), ("hh:2", 29, 27)])

    def test_duplicate_conflicts_are_neither_fixtures_nor_settlements(self):
        self.refresh(*(self.match(2026, number=i, final=True) for i in range(1, 7)))
        self.now += timedelta(days=1)
        items = [self.match(2027, number=i, final=True) for i in range(1, 7)]
        items[0]["state"]["score"]["current"] = "33-23"
        items[1]["homeTeam"]["id"] = 99
        items[2]["state"] = {"description": "Cancelled"}
        items[3]["date"] = "2027-01-13T19:00:00Z"
        items[4]["state"]["score"]["current"] = "10-0"
        items[5]["state"]["description"] = "Finished after extra time"  # missing halves
        self.refresh(*items)
        settlement = []
        with self.assertWarnsRegex(RuntimeWarning, "withheld: 6"):
            self.assertEqual(feed.load(self.root, self.now, settlement), ([], [], {}, set()))
        self.assertEqual(settlement, [])

    def test_matching_final_or_cancellation_is_independent_of_filename(self):
        self.now += timedelta(days=1)
        older, newer = self.match(2026, final=True), self.match(2027, final=True)
        newer["date"] = "2027-01-13T19:00:00+01:00"
        newer["state"] = {"description": "Finished after extra time",
                          "score": {"current": "33-32", "firstHalf": "14-13", "secondHalf": "15-14"}}
        cancelled = self.match(2026, number=2)
        cancelled["state"] = {"description": "Cancelled"}
        self.refresh(older, newer, cancelled, self.match(2027, number=2))
        settlement = []
        results, pending, _, off = feed.load(self.root, self.now, settlement)
        self.assertEqual((results, pending, off), (settlement, [], {"hh:2"}))
        self.assertEqual([r["event_id"] for r in settlement], ["hh:1"])

    def test_switch_off_retains_index_filter_and_ordinary_file_order(self):
        with patch.dict(os.environ, {}, clear=True):
            self.refresh(self.match(2027))
            self.assertEqual(list(self.root.glob("*.csv")), [])
            self.assertEqual(feed.load(self.root, self.now), ([], [], {}, set()))
        self.refresh(self.match(2027))
        self.now += timedelta(days=1)
        self.refresh(self.match(2026, final=True))
        with patch.dict(os.environ, {"HBT_WC_CALENDAR": "off"}):
            self.assertEqual([r["event_id"] for r in feed.load(self.root, self.now)[1]], ["hh:1"])

    def test_future_or_unverified_final_cannot_settle_or_create_an_offer(self):
        self.refresh(self.match(2027), self.match(2026, final=True))
        with self.assertWarnsRegex(RuntimeWarning, "withheld: 1"):
            self.assertEqual(feed.load(self.root, self.now), ([], [], {}, set()))
        self.now += timedelta(days=1)
        uncertain = self.match(2026, final=True)
        uncertain["state"] = {"description": "Finished unknown", "score": {
            "current": "29-27", "firstHalf": "14-13", "secondHalf": "15-14"}}
        self.refresh(uncertain)
        with self.assertWarnsRegex(RuntimeWarning, "withheld: 1"):
            self.assertEqual(feed.load(self.root, self.now), ([], [], {}, set()))

    def test_pending_repeat_and_conflict_with_third_copy(self):
        self.refresh(self.match(2027), self.match(2026))
        self.assertEqual([f["event_id"] for f in feed.load(self.root, self.now)[1]], ["hh:1"])
        self.now += timedelta(days=1)
        other = self.match(2025, final=True)
        other["state"]["score"]["current"] = "33-27"
        self.refresh(other, self.match(2026, final=True))
        with self.assertWarnsRegex(RuntimeWarning, "withheld: 1"):
            self.assertEqual(feed.load(self.root, self.now), ([], [], {}, set()))

    def test_partial_or_malformed_csv_evidence_does_not_abort_loading(self):
        self.refresh(self.match(2027), self.match(2026, final=True))
        pending = feed.read(self.root / "wc-men-2027.csv")["1"]
        final = feed.read(self.root / "wc-men-2026.csv")["1"]
        later = self.now + timedelta(days=1)
        for field in feed.FIELDS:
            broken = dict(final)
            broken.pop(field)
            self.assertIsNone(feed._wc_duplicate([pending, broken], later))
            self.assertIsNone(feed._wc_duplicate([pending, dict(final, **{field: None})], later))
        for changed in ({"id": "2"}, {"start_utc": "invalid"}, {"start_utc": "2027-01-13T18:00:00"}):
            self.assertIsNone(feed._wc_duplicate([pending, dict(final, **changed)], later))
