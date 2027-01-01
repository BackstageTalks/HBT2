import csv
import hashlib
import io
import json
import unittest
import zipfile

import hbt_ehf_archive_overlay as stage


def fixture(change_row=None, change_manifest=None, duplicate=False):
    raw_source = b"synthetic raw source\n"
    raw_hash = hashlib.sha256(raw_source).hexdigest()
    row = {
        "archive_match_id": "betdone-archive:synthetic",
        "source_file_sha256": raw_hash, "source_row": "2",
        "kickoff_utc_as_labelled": "2022-01-13T17:00:00+00:00",
        "home_source_name": "A", "away_source_name": "B",
        "country": "International", "competition": "European Championship",
        "calendar_year": "2022", "archive_only": "true", "native_match_id": "",
        "regular_home": "25", "regular_away": "20",
        **{field: "" for field in stage.PERIOD_FIELDS},
    }
    if change_row:
        change_row(row)
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(row))
    writer.writeheader()
    writer.writerow(row)
    if duplicate:
        writer.writerow(row)
    source = buf.getvalue().encode()
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("accepted_source_rows.csv", source)
        archive.writestr("raw/000/synthetic.csv", raw_source)
    zip_bytes = file.getvalue()
    zip_sha, csv_sha = stage._sha(zip_bytes), stage._sha(source)
    record = {
        "archive_match_id": "betdone-archive:synthetic",
        "source_file_sha256": raw_hash, "source_row": "2",
        "start_utc": "2022-01-13T17:00:00+00:00",
        "home": "A", "away": "B",
        "ft": [25, 20], "old_first": ["", ""], "old_second": ["", ""],
        "first": [12, 9], "second": [13, 11],
        "official_match_ref": "001",
        "official_detail_url": "https://history.eurohandball.com/ech/men/2022/match/1/001/synthetic",
    }
    manifest = {
        "schema": 1, "scope": stage.SCOPE, "source_zip_sha256": zip_sha,
        "source_csv_sha256": csv_sha, "records": [record],
    }
    if change_manifest:
        change_manifest(manifest)
    digest = stage._canonical_json(manifest)
    return zip_bytes, digest, dict(expected_zip=zip_sha, expected_csv=csv_sha,
                                   expected_manifest=stage._sha(digest),
                                   expected_matches=1)


def apply(fix, existing=None):
    raw, manifest, options = fix
    return stage._stage(raw, manifest, existing_overlay=existing, **options)


class TestEHFArchiveOverlay(unittest.TestCase):
    def test_default_off_and_exact_only(self):
        self.assertEqual(stage.stage_overlay(b"", b"").status, "disabled")
        self.assertEqual(stage.stage_overlay(b"", b"", enabled="on").status, "disabled")
        with self.assertRaisesRegex(ValueError, "zip_digest_mismatch"):
            stage.stage_overlay(b"", b"", enabled=True)

    def test_null_only_and_replay(self):
        fix = fixture()
        raw, manifest, _ = fix
        before = (stage._sha(raw), stage._sha(manifest))
        first = apply(fix)
        self.assertEqual((first.staged_matches, first.staged_fields), (1, 4))
        self.assertNotIn("betdone-archive:", repr(first))
        self.assertNotIn("overlay=", repr(first))
        self.assertEqual((first.source_rows, first.complete_before, first.complete_after), (1, 0, 1))
        item = json.loads(first.overlay)["records"][0]
        self.assertEqual(item["before"], dict.fromkeys(stage.PERIOD_FIELDS, ""))
        self.assertEqual(item["after"], dict(zip(stage.PERIOD_FIELDS, [12, 9, 13, 11])))
        self.assertEqual((stage._sha(raw), stage._sha(manifest)), before)
        replay = apply(fix, first.overlay)
        self.assertEqual((replay.status, replay.staged_matches, replay.staged_fields),
                         ("already_staged", 0, 0))
        self.assertEqual(replay.overlay, first.overlay)

    def test_changed_existing_overlay_rejected(self):
        with self.assertRaisesRegex(ValueError, "existing_overlay_conflict"):
            apply(fixture(), b"{}")

    def test_source_checksum(self):
        fix = fixture()
        with self.assertRaisesRegex(ValueError, "zip_digest_mismatch"):
            apply((fix[0] + b"x", fix[1], fix[2]))
        with self.assertRaisesRegex(ValueError, "manifest_digest_mismatch"):
            apply((fix[0], fix[1] + b"x", fix[2]))
        with self.assertRaisesRegex(ValueError, "manifest_scope"):
            apply((fix[0], fix[1], {**fix[2], "expected_csv": "wrong"}))
        data = json.loads(fix[1]); data["source_csv_sha256"] = "wrong"
        bad = stage._canonical_json(data)
        with self.assertRaisesRegex(ValueError, "csv_digest_mismatch"):
            apply((fix[0], bad, {**fix[2], "expected_csv": "wrong",
                                "expected_manifest": stage._sha(bad)}))

    def test_source_id_order_time_mismatch(self):
        for field in ("source_row", "kickoff_utc_as_labelled", "home_source_name", "away_source_name"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "candidate_identity_mismatch"):
                apply(fixture(change_row=lambda r: r.update({field: "different"})))

    def test_nonblank_even_if_equal_rejected(self):
        for field in stage.PERIOD_FIELDS:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "period_not_null"):
                apply(fixture(change_row=lambda r: r.update({field: "0"})))

    def test_not_archive(self):
        for field, value in (("native_match_id", "123"), ("archive_only", "false"),
                             ("calendar_year", "2021"), ("competition", "cup")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "not_archive_only"):
                apply(fixture(change_row=lambda r: r.update({field: value})))

    def test_duplicate_archive(self):
        with self.assertRaisesRegex(ValueError, "archive_id_collision"):
            apply(fixture(duplicate=True))

    def test_invalid_ft_and_periods(self):
        for field, value in (("ft", [24, 20]), ("first", [12, -9]),
                             ("second", [13, 10]), ("first", [True, 9])):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "regulation_arithmetic"):
                apply(fixture(change_manifest=lambda m: m["records"][0].update({field: value})))

    def test_bad_official_reference(self):
        with self.assertRaisesRegex(ValueError, "official_reference_mismatch"):
            apply(fixture(change_manifest=lambda m: m["records"][0].update(official_match_ref="002")))

    def test_raw_source_hash_mismatch(self):
        wrong = "a" * 64
        with self.assertRaisesRegex(ValueError, "raw_source_identity_mismatch"):
            apply(fixture(change_row=lambda r: r.update(source_file_sha256=wrong),
                          change_manifest=lambda m: m["records"][0].update(source_file_sha256=wrong)))

    def test_noncanonical_and_duplicate_json(self):
        raw, manifest, options = fixture()
        for bad in (manifest + b"\n", manifest.replace(b'"schema":1', b'"schema":1,"schema":1')):
            with self.subTest(), self.assertRaises(ValueError):
                apply((raw, bad, {**options, "expected_manifest": stage._sha(bad)}))


if __name__ == "__main__":
    unittest.main()
