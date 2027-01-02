"""Offline fixture-exact regression tests for the verified low-total exception."""
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
import unittest
from unittest.mock import patch

import hbt_feed as feed

NOW = datetime(2027, 1, 2, tzinfo=timezone.utc)
FILE = "es-women-2025.csv"
ROW = dict(zip(feed.FIELDS, ("152100865", "2026-03-18T19:00:00.000Z",
    "848380", "BM Elche Women", "850082", "Guardés Women",
    "Finished", "16-12", "8-2", "8-10", "23")))
KEY = ROW["id"]
EVENT = "hh:" + KEY
FLAG = "HBT_VERIFIED_LOW_TOTAL"


class _ReadOnlyFile:
    def __init__(self, folder, name):
        self.folder, self.name = folder, name
        self.stem = name.rsplit(".", 1)[0]

    def __lt__(self, other):
        return self.name < other.name

    def exists(self):
        return self.name in self.folder.contents

    def open(self, encoding=None, newline=None):
        return io.StringIO(self.folder.contents[self.name])

    def read_text(self, encoding=None):
        return self.folder.contents[self.name]


class _ReadOnlyFolder:
    """In-memory files; loader still exercises the real DictReader and checks."""
    def __init__(self, files):
        self.contents = dict(files)

    def __truediv__(self, name):
        return _ReadOnlyFile(self, name)

    def glob(self, pattern):
        if pattern != "*-20??.csv":
            raise AssertionError(pattern)
        return [_ReadOnlyFile(self, k) for k in self.contents if k.endswith(".csv")]


def _csv(rows):
    out = io.StringIO()
    table = csv.DictWriter(out, feed.FIELDS, lineterminator="\n")
    table.writeheader()
    table.writerows(rows)
    return out.getvalue()


def _baseline():
    start = datetime(2025, 11, 1, tzinfo=timezone.utc)
    return [dict(ROW, id=str(1000+i), start_utc=(start+timedelta(days=i)).isoformat(),
                 score="30-22", first="15-11", second="15-11")
            for i in range(120)]


def _load(rows, flag=None, filename=FILE, extra=None, now=NOW, corrections=None):
    data = {filename: _csv(rows)}
    for name, entries in (extra or {}).items():
        data[name] = _csv(entries)
    if corrections is not None:
        data["corrections.json"] = json.dumps(corrections)
    folder = _ReadOnlyFolder(data)
    settlement = []
    with patch.dict(os.environ, {} if flag is None else {FLAG: flag}, clear=True):
        result, fixtures, teams, off = feed.load(folder, now, settlement)
    if folder.contents != data:
        raise AssertionError("loader mutated input")
    return result, settlement, fixtures, teams, off


class VerifiedLowTotal(unittest.TestCase):
    def events(self, rows):
        return {r["event_id"]: (r["home_goals"], r["away_goals"]) for r in rows}

    def test_exact_default_off_and_one_added_to_actual_model_and_settlement(self):
        forfeit = dict(ROW, id="99999", start_utc="2026-04-01T18:00:00.000Z",
                       score="29-0", first="14-0", second="15-0")
        rows = _baseline() + [ROW, forfeit]
        disabled = _load(rows)
        active = _load(rows, "on")
        self.assertEqual(len(disabled[0]), 120)
        self.assertEqual(len(active[0]), 121)
        self.assertEqual(len(active[1]), len(disabled[1]) + 1)
        for before, after in zip(disabled[:2], active[:2]):
            self.assertEqual(self.events(after), dict(self.events(before), **{EVENT: (16, 12)}))
            self.assertNotIn("hh:99999", self.events(after))
        self.assertEqual(active[2:], disabled[2:])
        self.assertEqual(_load(rows, "on"), active)  # same read-only replay

    def test_only_exact_switch_value(self):
        for flag in ("", "off", "true", "ON", "on "):
            self.assertNotIn(EVENT, self.events(_load([ROW], flag)[1]))

    def test_mismatch_identity_time_status_score_and_components_held(self):
        for overrides in ({"id": "123"}, {"home_id": "850082", "away_id": "848380"},
                          {"home": "BM other"}, {"away": "Guest"},
                          {"start_utc": "2026-03-18T19:01:00.000Z"},
                          {"week": "22"}, {"status": "Finished after extra time"},
                          {"status": "Awarded"}, {"score": "15-12"},
                          {"first": "7-2", "second": "9-10"}):
            with self.subTest(overrides=overrides):
                result, settlement, *_ = _load([dict(ROW, **overrides)], "on")
                self.assertEqual(result, [])
                self.assertEqual(settlement, [])

    def test_wrong_file_or_league_and_all_duplicates_held(self):
        for result in (_load([ROW], "on", "es-women-2026.csv"),
                       _load([ROW], "on", "nl-eredivisie-2025.csv"),
                       _load([ROW, ROW], "on"),
                       _load([ROW], "on", extra={"es-women-2026.csv": [ROW]}),
                       _load([ROW], "on", extra={"nl-eredivisie-2026.csv": [ROW]})):
            self.assertEqual(result[:2], ([], []))

    def test_native_duplicate_fixture_under_other_id_is_held(self):
        other = dict(ROW, id="765", score="31-12", first="15-2", second="16-10")
        for row in (other, dict(other, start_utc="2026-03-18T20:00:00+01:00"),
                    dict(other, home_id=ROW["away_id"], away_id=ROW["home_id"])):
            actual = _load([ROW, row], "on")
            self.assertNotIn(EVENT, self.events(actual[1]))
            self.assertIn("hh:765", self.events(actual[1]))

    def test_future_and_correction_precedence(self):
        self.assertEqual(_load([ROW], "on", now=datetime(2026, 3, 17, tzinfo=timezone.utc))[:2], ([], []))
        correction = {KEY: {"league": "es-women", "start_utc": ROW["start_utc"],
                            "was": ROW["score"], "score": "17-11", "proof": ["synthetic"]}}
        self.assertEqual(_load([ROW], "on", corrections=correction)[:2], ([], []))
        correction[KEY]["score"] = "21-12"
        self.assertEqual(self.events(_load([ROW], "on", corrections=correction)[1]), {EVENT: (21, 12)})

    def test_generic_forfeit_gate_unchanged(self):
        with patch.dict(os.environ, {FLAG: "on"}, clear=True):
            self.assertIsNone(feed.regulation(ROW))
            self.assertIsNone(feed.regulation(dict(ROW, score="29-0", first="14-0", second="15-0")))
            self.assertEqual(feed.regulation(dict(ROW, score="16-14")), (16, 14))


if __name__ == "__main__":
    unittest.main()
