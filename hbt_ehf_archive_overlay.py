"""Read-only, exact EHF EURO 2022 research archive overlay staging.

No provider, GitHub, filesystem, canonical HDB or model integrations. Caller must
separately obtain exact review/owner approval before persisting returned bytes.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass, field

ZIP_SHA = "298899b6a6343153cfa1f088a1881bc78682d603bf51b31e18ad256230cc0e50"
CSV_SHA = "c4175194ad85982cc9877ef2e5aba6e0f9bd7bfb4f2e690e643538ffba322d4e"
CANDIDATE_SHA = "cb82cf8dea138df6ffdfab94b1c2f79b33620270cbab76961c58dc324a37e0ac"
MATCHES = 17
SCOPE = "archive-only official EHF review candidates, no canonical match identity"
PERIOD_FIELDS = ("half1_home", "half1_away", "half2_home", "half2_away")
IDENTITY_FIELDS = {
    "archive_match_id": "archive_match_id",
    "source_file_sha256": "source_file_sha256",
    "source_row": "source_row",
    "start_utc": "kickoff_utc_as_labelled",
    "home": "home_source_name",
    "away": "away_source_name",
}


@dataclass(frozen=True)
class Stage:
    # Private bytes; do not print or publish in any public report/log.
    overlay: bytes | None = field(repr=False)
    status: str
    staged_matches: int
    staged_fields: int
    source_rows: int = 0
    complete_before: int = 0
    complete_after: int = 0


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode()


def _require(condition, code):
    if not condition:
        # Error codes intentionally contain no raw rows, names, credentials.
        raise ValueError(code)


def _mapping(pairs):
    out = {}
    for key, value in pairs:
        _require(key not in out, "duplicate_json_key")
        out[key] = value
    return out


def _read_manifest(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_mapping)
    _require(_canonical_json(obj) == raw, "noncanonical_manifest")
    return obj


def _pair(values):
    return (isinstance(values, list) and len(values) == 2 and
            all(type(value) is int and value >= 0 for value in values))


def _coherent(row):
    try:
        ft = [int(row["regular_home"]), int(row["regular_away"])]
        halves = [int(row[field]) for field in PERIOD_FIELDS]
    except (ValueError, KeyError, TypeError):
        return False
    return (all(value >= 0 for value in ft + halves)
            and halves[0] + halves[2] == ft[0]
            and halves[1] + halves[3] == ft[1])


def stage_overlay(archive_zip: bytes, candidate_manifest: bytes, *,
                  enabled: bool = False,
                  existing_overlay: bytes | None = None) -> Stage:
    """Return prospective private overlay bytes only; default-OFF, no writes.

    Existing exact overlay yields zero additions. Any different/partial
    existing overlay, source/manifest mismatch, nonblank field or identity
    collision raises without returning any output. Persisting the returned
    bytes requires a separate explicit approval and private storage operation.
    """
    if enabled is not True:
        return Stage(None, "disabled", 0, 0)
    return _stage(archive_zip, candidate_manifest, existing_overlay=existing_overlay,
                  expected_zip=ZIP_SHA, expected_csv=CSV_SHA,
                  expected_manifest=CANDIDATE_SHA, expected_matches=MATCHES)


def _stage(archive_zip, candidate_manifest, *, existing_overlay,
           expected_zip, expected_csv, expected_manifest, expected_matches):
    # The private helper lets synthetic offline tests use separate fixtures;
    # the public entry point only accepts the reviewed production constants.
    _require(_sha(archive_zip) == expected_zip, "zip_digest_mismatch")
    _require(_sha(candidate_manifest) == expected_manifest, "manifest_digest_mismatch")
    manifest = _read_manifest(candidate_manifest)
    _require(set(manifest) == {"schema", "scope", "source_zip_sha256",
                              "source_csv_sha256", "records"}, "manifest_schema")
    _require(type(manifest["schema"]) is int and manifest["schema"] == 1
             and manifest["scope"] == SCOPE
             and manifest["source_zip_sha256"] == expected_zip
             and manifest["source_csv_sha256"] == expected_csv, "manifest_scope")
    records = manifest["records"]
    _require(isinstance(records, list) and len(records) == expected_matches,
             "candidate_count_mismatch")
    with zipfile.ZipFile(io.BytesIO(archive_zip)) as archive:
        members = archive.namelist()
        _require(len(set(members)) == len(members), "duplicate_zip_member")
        source_bytes = archive.read("accepted_source_rows.csv")
        _require(_sha(source_bytes) == expected_csv, "csv_digest_mismatch")
        raw_hashes = {_sha(archive.read(name)) for name in members
                      if name.startswith("raw/") and name.endswith(".csv")}
    reader = csv.DictReader(io.StringIO(source_bytes.decode("utf-8-sig"), newline=""))
    required = set(IDENTITY_FIELDS.values()) | set(PERIOD_FIELDS) | {
        "country", "competition", "calendar_year", "archive_only",
        "native_match_id", "regular_home", "regular_away",
    }
    _require(reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames)
             and required <= set(reader.fieldnames), "csv_schema")
    rows = list(reader)
    _require(all(None not in row and None not in row.values() for row in rows),
             "malformed_csv_row")
    by_id = {}
    for row in rows:
        key = row["archive_match_id"]
        _require(bool(key) and key not in by_id, "archive_id_collision")
        by_id[key] = row
    before = sum(_coherent(row) for row in rows)
    refs, target_ids, source_row_keys = set(), set(), set()
    overlay_rows = []
    for record in records:
        _require(isinstance(record, dict) and set(IDENTITY_FIELDS) <= set(record),
                 "candidate_schema")
        key = record["archive_match_id"]
        ref = record.get("official_match_ref")
        _require(isinstance(key, str) and key.startswith("betdone-archive:")
                 and key not in target_ids and key in by_id,
                 "candidate_identity_collision")
        _require(isinstance(ref, str) and re.fullmatch(r"[0-9]{3}", ref)
                 and ref not in refs, "official_reference_collision")
        official = record.get("official_detail_url")
        _require(isinstance(official, str) and official.startswith(
            "https://history.eurohandball.com/ech/men/2022/match/1/" + ref + "/"),
            "official_reference_mismatch")
        row = by_id[key]
        _require(all(row[value] == record[name] for name, value in IDENTITY_FIELDS.items()),
                 "candidate_identity_mismatch")
        source_key = (row["source_file_sha256"], row["source_row"])
        _require(source_key not in source_row_keys
                 and source_key[0] in raw_hashes, "raw_source_identity_mismatch")
        _require(row["country"] == "International"
                 and row["competition"] == "European Championship"
                 and row["calendar_year"] == "2022"
                 and row["archive_only"] == "true"
                 and row["native_match_id"] == "", "not_archive_only")
        _require(record.get("old_first") == ["", ""]
                 and record.get("old_second") == ["", ""]
                 and all(row[field] == "" for field in PERIOD_FIELDS),
                 "period_not_null")
        ft, first, second = record.get("ft"), record.get("first"), record.get("second")
        _require(all(_pair(pair) for pair in (ft, first, second))
                 and [str(value) for value in ft] ==
                 [row["regular_home"], row["regular_away"]]
                 and all(first[i] + second[i] == ft[i] for i in range(2)),
                 "regulation_arithmetic")
        change = dict(zip(PERIOD_FIELDS, first + second))
        virtual = {**row, **{field: str(value) for field, value in change.items()}}
        _require(not _coherent(row) and _coherent(virtual), "coverage_not_improved")
        overlay_rows.append({
            **{name: record[name] for name in IDENTITY_FIELDS},
            "regular_home": ft[0], "regular_away": ft[1],
            "before": {field: "" for field in PERIOD_FIELDS}, "after": change,
            "official_match_ref": ref, "official_detail_url": official,
            "period_corroboration_url": record.get(
                "official_or_independent_period_corroboration", official),
        })
        target_ids.add(key)
        refs.add(ref)
        source_row_keys.add(source_key)
    payload = {
        "schema": "blinq-hdb-betdone-ehf-euro2022-period-overlay-v1",
        "scope": SCOPE,
        "source_zip_sha256": expected_zip,
        "source_csv_sha256": expected_csv,
        "candidate_manifest_sha256": expected_manifest,
        "records": sorted(overlay_rows, key=lambda row: row["official_match_ref"]),
    }
    result = _canonical_json(payload)
    if existing_overlay is not None:
        _require(existing_overlay == result, "existing_overlay_conflict")
        return Stage(result, "already_staged", 0, 0, len(rows), before,
                     before + expected_matches)
    return Stage(result, "candidate_ready", expected_matches,
                 expected_matches * len(PERIOD_FIELDS), len(rows), before,
                 before + expected_matches)
