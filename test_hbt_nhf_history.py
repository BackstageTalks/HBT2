"""Synthetic tests; no private manifest, actual team ID or provider calls."""
from copy import deepcopy
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import hbt_nhf_history as nhf

NOW = datetime(2027, 1, 2, tzinfo=timezone.utc)
START = datetime(2025, 7, 2, tzinfo=timezone.utc)
FIELDS = ("id", "start_utc", "home_id", "home", "away_id", "away", "status", "score", "first", "second", "week")


class TestNHFHistory(unittest.TestCase):
    def setUp(self):
        provider = []
        candidates = []
        for i, (home, away) in enumerate((str(h), str(a)) for h in range(100, 114) for a in range(100, 114) if h != a):
            row = dict(zip(FIELDS, (str(990000 + i), (START + timedelta(days=i)).isoformat(),
                                    home, "Synthetic " + home, away, "Synthetic " + away, "Finished",
                                    "34-27", "17-13", "17-14", "")))
            if i < 12:
                row["id"] = "nhf:" + row["id"]
                row["official"] = "https://www.handball.no/system/kamper/kamp/?matchid=" + row["id"][4:]
                row["evidence"] = "nhf"
                if i == 0:
                    row["first"] = row["second"] = ""
                    row["evidence"] = "club_ft+hux_id_time; held_secondary_ht"
                candidates.append(row)
            else:
                provider.append(row)
        for i in range(20):
            provider.append(dict(provider[i], id=str(999000 + i),
                                 start_utc=(START + timedelta(days=200+i)).isoformat(), week="Playoff"))
        table = io.StringIO()
        writer = csv.DictWriter(table, FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(provider)
        self.raw = table.getvalue().encode()
        self.manifest = {"schema": 1, "stage_only": True, "source_namespace": "nhf",
                         "league": "no-women", "season": "2025", "expected_regular": 182,
                         "existing_regular": 170, "expected_playoff_count": 20,
                         "source_turnid": 123, "source_url": "https://www.handball.no/system/kamper/turnering/?turnid=123",
                         "source_blob": nhf.git_blob(self.raw), "rows": candidates}
        self.rows = [dict(event_id="hh:"+r["id"], league="no-women", start_utc=nhf.utc(r["start_utc"]),
                          home_team_id="no-women:"+r["home_id"], away_team_id="no-women:"+r["away_id"],
                          home_goals=34, away_goals=27) for r in provider]
        self.fixtures = []
        self.settlement = deepcopy(self.rows)
        self.ledger = {"picks": [], "forecasts": []}

    def encoded(self):
        return json.dumps(self.manifest).encode()

    def run_prepare(self, rows=None, raw=None, pin=None, now=NOW):
        manifest = self.encoded()
        return nhf.prepare(self.raw if raw is None else raw, manifest,
                           hashlib.sha256(manifest).hexdigest() if pin is None else pin,
                           self.rows if rows is None else rows, self.fixtures, self.settlement, self.ledger, now)

    def test_append_and_replay_no_overwrite(self):
        before = deepcopy((self.rows, self.fixtures, self.settlement, self.ledger))
        rows, count = self.run_prepare()
        self.assertEqual((count, len(rows)), (12, 202))
        self.assertEqual(rows[:190], self.rows)
        self.assertTrue(all(r["event_id"].startswith("nhf:") for r in rows[190:]))
        self.assertEqual(self.run_prepare(rows=rows), (rows, 0))
        self.assertEqual((self.rows, self.fixtures, self.settlement, self.ledger), before)

    def test_hash_pin_mismatch(self):
        with self.assertRaisesRegex(nhf.Rejected, "manifest hash"):
            self.run_prepare(pin="0"*64)

    def test_raw_changed(self):
        with self.assertRaisesRegex(nhf.Rejected, "raw snapshot changed"):
            self.run_prepare(raw=self.raw + b"\n")

    def test_missing_base_history(self):
        with self.assertRaisesRegex(nhf.Rejected, "missing or moved base history"):
            self.run_prepare(rows=self.rows[1:])

    def test_prior_different_score(self):
        rows, _ = self.run_prepare()
        rows[-1] = dict(rows[-1], home_goals=33)
        with self.assertRaisesRegex(nhf.Rejected, "prior event differs"):
            self.run_prepare(rows=rows)

    def test_issued_id(self):
        self.ledger["picks"].append({"event_id": self.manifest["rows"][0]["id"]})
        with self.assertRaisesRegex(nhf.Rejected, "candidate ID already issued"):
            self.run_prepare()

    def test_live_source_id(self):
        self.fixtures.append({"event_id": self.manifest["rows"][0]["id"]})
        with self.assertRaisesRegex(nhf.Rejected, "candidate ID already issued"):
            self.run_prepare()

    def test_different_provider_id_same_team_day(self):
        r = self.manifest["rows"][0]
        self.fixtures.append({"event_id":"hh:123", "league":"no-women", "start_utc":r["start_utc"],
                              "home_team_id":"no-women:"+r["home_id"], "away_team_id":"no-women:"+r["away_id"]})
        with self.assertRaisesRegex(nhf.Rejected, "existing match/team-day collision"):
            self.run_prepare()

    def test_wrong_home_name(self):
        self.manifest["rows"][0]["home"] = "Wrong"
        with self.assertRaisesRegex(nhf.Rejected, "team crosswalk"):
            self.run_prepare()

    def test_bad_half(self):
        self.manifest["rows"][1]["first"] = "18-13"
        with self.assertRaisesRegex(nhf.Rejected, "halftime mismatch"):
            self.run_prepare()

    def test_off_no_files_read(self):
        rows, info = nhf.load(None, self.rows, self.fixtures, self.settlement, self.ledger, NOW, {})
        self.assertIs(rows, self.rows)
        self.assertIsNone(info)

    def test_on_missing_manifest_fails_closed(self):
        with patch("pathlib.Path.read_bytes", side_effect=FileNotFoundError):
            rows, info = nhf.load(Path("."), self.rows, self.fixtures, self.settlement,
                                   self.ledger, NOW, {nhf.FLAG:"on", nhf.PIN:"0"*64})
            self.assertIs(rows, self.rows)
            self.assertEqual(info, "NHF history: validation unavailable; no overlay")
