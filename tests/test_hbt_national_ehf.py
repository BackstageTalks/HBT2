import hashlib
import io
import os
import unittest
from unittest.mock import patch

import hbt_nations as n


class Source:
    def __init__(self, value):
        self.raw = value.encode("utf-8")

    def read_bytes(self):
        return self.raw

    def open(self, **kwargs):
        return io.StringIO(self.raw.decode("utf-8"), newline="")


HEADER = "event_id,start_utc,home_id,home,away_id,away,home_goals,away_goals,at\n"
BASE = HEADER + (
    "hh:1,2023-01-01T10:00:00+00:00,2021909,Croatia,2229553,Greece,34,25,1\n"
    "hh:2,2023-01-01T11:00:00+00:00,2236361,Montenegro,2232957,Kosovo,30,20,1\n"
)


class VerifiedNationalEHFTests(unittest.TestCase):
    def load(self, value=BASE, flag="on", pin=None):
        source = Source(value)
        with patch.dict(os.environ, {"HBT_NATIONAL_EHF_GAPS": flag}), patch.object(
            n, "NATIONAL_EHF_BASE_SHA256", pin or hashlib.sha256(source.raw).hexdigest()
        ):
            return n.history(source)

    def test_default_off_unchanged(self):
        rows, _ = self.load(flag="")
        self.assertEqual(["hh:1", "hh:2"], [r["event_id"] for r in rows])

    def test_exact_append_and_replay(self):
        before, teams = self.load(flag="")
        after, names = self.load()
        self.assertEqual(before, after[:2])
        self.assertEqual(teams, names)
        self.assertEqual(["ehf:202411010102049", "ehf:202411010102074"],
                         [r["event_id"] for r in after[2:]])
        self.assertEqual([(33, 25), (29, 20)], [(r["home_goals"], r["away_goals"]) for r in after[2:]])
        self.assertEqual(after, n._with_verified_ehf(after, {k: v["name"] for k, v in names.items()}))

    def test_changed_checksum_does_not_append(self):
        with self.assertLogs(level="WARNING"):
            rows, _ = self.load(pin="0" * 64)
        self.assertEqual(2, len(rows))

    def test_same_fixture_future_api_reconciliation_does_not_duplicate(self):
        existing = BASE + "hh:3,2022-10-12T16:00:00+00:00,2021909,Croatia,2229553,Greece,33,25,1\n"
        rows, _ = self.load(existing)
        self.assertEqual(["hh:1", "hh:2", "hh:3", "ehf:202411010102074"], [r["event_id"] for r in rows])

    def test_score_or_time_conflict_holds_whole_batch(self):
        for score, stamp in (("32", "16:00"), ("33", "15:00")):
            data = BASE + f"hh:3,2022-10-12T{stamp}:00+00:00,2021909,Croatia,2229553,Greece,{score},25,1\n"
            with self.assertLogs(level="WARNING"):
                rows, _ = self.load(data)
            self.assertEqual(3, len(rows))

    def test_ambiguous_team_holds_whole_batch(self):
        data = BASE + "hh:3,2023-01-03T10:00:00+00:00,9,Croatia,2229553,Greece,34,25,1\n"
        with self.assertLogs(level="WARNING"):
            rows, _ = self.load(data)
        self.assertEqual(3, len(rows))

    def test_feed_join_preserves_no_old_duplicates(self):
        rows, _ = self.load()
        self.assertEqual(([], []), n.join([dict(r, event_id="hh:later-api") for r in rows[2:]], []))
