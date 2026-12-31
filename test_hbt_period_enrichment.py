from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hbt_feed as feed
from hbt_period_enrichment import audit_rows, enriched, load_manifest, main

NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
FILE = "nl-eredivisie-2026.csv"
ROW = dict(zip(feed.FIELDS, ("99", "2026-10-25T18:00:00Z", "1", "A", "2", "B",
                             "Finished", "31-30", "", "16-14", "3")))
ITEM = {"file": FILE, "start_utc": ROW["start_utc"], "home_id": "1", "away_id": "2",
        "score": "31-30", "old_first": "", "old_second": "16-14", "first": "15-16",
        "second": "16-14", "evidence_blob": "a"*40}


class PeriodEnrichment(unittest.TestCase):
    def view(self, row=ROW, item=ITEM, filename=FILE, now=NOW, corrections=()):
        return enriched({"99": row}, filename, {"99": item}, now, corrections)["99"]

    def test_exact_null_only_idempotent(self):
        changed = self.view()
        self.assertEqual(changed, dict(ROW, first="15-16"))
        self.assertEqual(ROW["first"], "")
        self.assertEqual(self.view(changed), changed)
        second_only = dict(ITEM, old_first="15-16", old_second="")
        self.assertEqual(self.view(dict(ROW, first="15-16", second=""), second_only),
                         dict(ROW, first="15-16"))
        both = self.view(dict(ROW, second=""), dict(ITEM, old_second=""))
        self.assertEqual(both, dict(ROW, first="15-16"))

    def test_preserve_nonempty_and_provider_disagreement(self):
        for row in (dict(ROW, first="17-14"), dict(ROW, second="16-15"),
                    dict(ROW, second=""), dict(ROW, first=None)):
            with self.subTest(row=row):
                self.assertEqual(self.view(row), row)
        self.assertEqual(self.view(item=dict(ITEM, old_second="13-16")), ROW)
        self.assertEqual(self.view(item=dict(ITEM, old_first="15-16")), ROW)

    def test_exact_identity_final_and_regular_only(self):
        for row in (dict(ROW, id="100"), dict(ROW, home_id="2", away_id="1"),
                    dict(ROW, start_utc="2026-10-25T18:01:00Z"),
                    dict(ROW, status="Finished after extra time"),
                    dict(ROW, status="Not started"), dict(ROW, score="31-31")):
            with self.subTest(row=row):
                self.assertEqual(self.view(row), row)
        self.assertEqual(self.view(filename="nl-eredivisie-2025.csv"), ROW)
        self.assertEqual(self.view(now=datetime(2026, 10, 1, tzinfo=timezone.utc)), ROW)
        self.assertEqual(self.view(corrections={"99": object()}), ROW)

    def test_invalid_or_unproven_values(self):
        for item in (dict(ITEM, first="14-16"), dict(ITEM, first="15--16"),
                     dict(ITEM, first=0), dict(ITEM, evidence_blob=""), dict(ITEM, extra=True),
                     dict(ITEM, home_id=""), dict(ITEM, first="015-16"), None, []):
            with self.subTest(item=item):
                self.assertEqual(self.view(item=item), ROW)

    def test_missing_and_duplicate_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(load_manifest(folder), {})
            path = folder / "period-enrichments.json"
            path.write_text('{"99": {}, "99": {}}')
            with self.assertWarnsRegex(RuntimeWarning, "manifest withheld"):
                self.assertEqual(load_manifest(folder), {})
            path.write_text("[]")
            with self.assertWarns(RuntimeWarning):
                self.assertEqual(load_manifest(folder), {})

    def test_load_entry_point_unchanged_scores_and_readonly_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / FILE
            feed.store(path, {"99": ROW})
            before = path.read_bytes()
            baseline_settlement = []
            baseline = feed.load(folder, NOW, baseline_settlement)
            (folder / "period-enrichments.json").write_text(json.dumps({"99": ITEM}))
            enriched_settlement = []
            with patch.object(feed, "regulation", wraps=feed.regulation) as observed:
                self.assertEqual(feed.load(folder, NOW, enriched_settlement), baseline)
                self.assertEqual(observed.call_args_list[0].args[0]["first"], "15-16")
            self.assertEqual(enriched_settlement, baseline_settlement)
            self.assertEqual(path.read_bytes(), before)
            # Ordinary upstream refresh keeps the raw evidence separate. A
            # later conflicting provider first half must be preserved.
            refreshed = dict(ROW, first="17-14")
            feed.store(path, {"99": refreshed})
            with patch.object(feed, "regulation", wraps=feed.regulation) as observed:
                feed.load(folder, NOW)
                self.assertEqual(observed.call_args_list[0].args[0]["first"], "17-14")
            self.assertEqual(feed.read(path), {"99": refreshed})

    def test_audit_changed_cells_held_and_replay(self):
        other = dict(ROW, id="100", first="15-16")
        files = {FILE: {"99": ROW, "100": other}}
        report = audit_rows(files, {"99": ITEM, "100": ITEM, "101": ITEM}, NOW)
        self.assertEqual((report["changed_rows"], report["changed_half_cells"],
                          report["already_identical"], report["held"]), (1, 1, 1, 1))
        self.assertEqual((report["regular_finals"], report["complete_periods_before"],
                          report["complete_periods_after"], report["replay_changed_rows"]), (2, 1, 2, 0))

    def test_audit_cli_reports_aggregate_only(self):
        import contextlib
        import hashlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / FILE
            feed.store(path, {"99": ROW})
            manifest = folder / "test.json"
            raw = json.dumps({"99": ITEM}).encode()
            manifest.write_bytes(raw)
            capture = io.StringIO()
            args = ["hbt_period_enrichment", "--feed", tmp, "--manifest", str(manifest),
                    "--as-of", NOW.isoformat()]
            with patch("sys.argv", args), contextlib.redirect_stdout(capture):
                self.assertEqual(main(), 0)
            report = json.loads(capture.getvalue())
            self.assertEqual(report["manifest_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(report["changed_rows"], 1)
            self.assertNotIn("99", report)
            self.assertEqual(feed.read(path), {"99": ROW})

    def test_duplicate_native_fixture_is_not_enriched(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / FILE
            feed.store(path, {"99": ROW})
            row_line = path.read_text().splitlines()[1]
            with path.open("a") as out:
                out.write(row_line + "\n")
            rows, duplicates = feed.read_with_duplicates(path)
            self.assertEqual(duplicates, {"99"})
            self.assertEqual(audit_rows({FILE: rows}, {"99": ITEM}, NOW,
                             duplicates={FILE: duplicates})["held"], 1)
            (folder / "period-enrichments.json").write_text(json.dumps({"99": ITEM}))
            with patch.object(feed, "regulation", wraps=feed.regulation) as observed:
                feed.load(folder, NOW)
                self.assertEqual(observed.call_args_list[0].args[0]["first"], "")

    def test_existing_score_correction_dominates_period_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / FILE
            feed.store(path, {"99": ROW})
            (folder / "corrections.json").write_text(json.dumps({"99": {
                "league": "nl-eredivisie", "start_utc": ROW["start_utc"], "was": ROW["score"],
                "score": "32-30", "proof": ["synthetic"]}}))
            candidate = dict(ITEM, score="32-30", old_second="", first="16-16")
            (folder / "period-enrichments.json").write_text(json.dumps({"99": candidate}))
            settlement = []
            with patch.object(feed, "regulation", wraps=feed.regulation) as observed:
                feed.load(folder, NOW, settlement)
                self.assertEqual(observed.call_args_list[0].args[0]["first"], "")
                self.assertEqual(observed.call_args_list[0].args[0]["second"], "")
            self.assertEqual([(x["home_goals"], x["away_goals"]) for x in settlement], [(32, 30)])
            self.assertEqual(feed.read(path), {"99": ROW})


if __name__ == "__main__":
    unittest.main()
