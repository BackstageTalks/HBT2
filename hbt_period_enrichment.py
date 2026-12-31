"""Read-only, evidence-bound period enrichment for regular-time HBT feed rows.

The raw feed is never rewritten. No file means no enrichment; malformed
manifests are ignored with a fixed, non-sensitive warning. This module has
no provider, prediction or publishing logic.
"""
from datetime import datetime, timezone
import argparse
import hashlib
from pathlib import Path
import json
import re
import warnings

FIELDS = {"file", "start_utc", "home_id", "away_id", "score", "old_first",
          "old_second", "first", "second", "evidence_blob"}


def _unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def load_manifest(folder):
    path = folder / "period-enrichments.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
        if not isinstance(data, dict):
            raise ValueError("invalid period manifest")
    except (OSError, ValueError):
        warnings.warn("Period enrichment manifest withheld", RuntimeWarning)
        return {}
    return data


def _pair(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]?)-(?:0|[1-9][0-9]?)", value):
        return None
    return tuple(map(int, value.split("-")))


def _valid(row, event_id, filename, item, now):
    if not isinstance(item, dict) or set(item) != FIELDS:
        return False
    if not all(isinstance(v, str) for v in item.values()):
        return False
    if not re.fullmatch(r"[a-f0-9]{40}", item["evidence_blob"]):
        return False
    if item["file"] != filename or row.get("status") != "Finished" or row.get("id") != event_id:
        return False
    if not event_id or not item["home_id"] or not item["away_id"] or item["home_id"] == item["away_id"]:
        return False
    if any(row.get(k) != item[k] for k in ("start_utc", "home_id", "away_id", "score")):
        return False
    try:
        start = datetime.fromisoformat(item["start_utc"].replace("Z", "+00:00"))
        if start.tzinfo is None or now.tzinfo is None or start > now:
            return False
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False
    ft, first, second = (_pair(item[k]) for k in ("score", "first", "second"))
    if not ft or not first or not second or sum(ft) < 30:
        return False
    if tuple(a+b for a, b in zip(first, second)) != ft:
        return False
    if item["old_first"] and item["old_second"]:
        return False
    for field in ("first", "second"):
        expected, candidate = item["old_" + field], item[field]
        if expected and expected != candidate:
            return False
        # A refreshed provider may independently supply the same previously
        # missing value. Never overwrite that value or any disagreement.
        current = row.get(field)
        if expected and current != expected:
            return False
        if not expected and current not in ("", candidate):
            return False
    return True


def enriched(rows, filename, manifest, now, correction_ids=()):
    """Return a view; fill blanks only. A score-corrected ID is never eligible."""
    out = dict(rows)
    for event_id, item in manifest.items():
        row = rows.get(event_id)
        if row is None or event_id in correction_ids or not _valid(row, event_id, filename, item, now):
            continue
        changed = {field: item[field] for field in ("first", "second") if row.get(field) == ""}
        if changed:
            out[event_id] = dict(row, **changed)
    return out


def audit_rows(files, manifest, now, correction_ids=(), duplicates=None):
    """Aggregate only; use identical matching logic for review and replay."""
    changed_rows = changed_cells = already_identical = replay_changed = 0
    before_complete = after_complete = regular_finals = 0
    seen = set()
    for filename, rows in files.items():
        blocked = set(correction_ids) | set((duplicates or {}).get(filename, ()))
        view = enriched(rows, filename, manifest, now, blocked)
        replay = enriched(view, filename, manifest, now, blocked)
        replay_changed += sum(replay[k] != view[k] for k in view)
        for key, row in rows.items():
            ft, first, second = (_pair(row.get(k)) for k in ("score", "first", "second"))
            if row.get("status") == "Finished" and ft and sum(ft) >= 30:
                regular_finals += 1
                before_complete += int(bool(first and second and tuple(a+b for a,b in zip(first,second)) == ft))
                first, second = (_pair(view[key].get(k)) for k in ("first", "second"))
                after_complete += int(bool(first and second and tuple(a+b for a,b in zip(first,second)) == ft))
            item = manifest.get(key)
            if (key in seen or key in blocked or
                    not _valid(row, key, filename, item, now)):
                continue
            seen.add(key)
            if row != view[key]:
                changed_rows += 1
                changed_cells += sum(row.get(k) != view[key].get(k) for k in ("first", "second"))
            else:
                already_identical += 1
    return {"requested": len(manifest), "changed_rows": changed_rows,
            "changed_half_cells": changed_cells, "changed_goal_components": changed_cells*2,
            "already_identical": already_identical, "held": len(manifest)-len(seen),
            "replay_changed_rows": replay_changed, "regular_finals": regular_finals,
            "complete_periods_before": before_complete, "complete_periods_after": after_complete}


def main():
    parser = argparse.ArgumentParser(description="Read-only HDB period manifest coverage audit")
    parser.add_argument("--feed", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--as-of", required=True, help="Pinned aware UTC timestamp")
    args = parser.parse_args()
    try:
        # Import lazily to avoid the feed's normal import of our pure helper.
        from hbt_feed import LEAGUES, OFFICIAL, corrected, read_with_duplicates
        moment = datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
        if moment.utcoffset() is None or moment.utcoffset().total_seconds() != 0:
            raise ValueError("invalid-clock")
        raw = args.manifest.read_bytes()
        manifest = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(manifest, dict):
            raise ValueError("invalid-manifest")
        corrections = args.feed / "corrections.json"
        fixes = json.loads(corrections.read_text(encoding="utf-8")) if corrections.exists() else {}
        files, duplicates = {}, {}
        for path in sorted(args.feed.glob("*-20??.csv")):
            league = path.stem[:-5]
            if league not in {x[2] for x in LEAGUES} - OFFICIAL:
                continue
            rows, duplicates[path.name] = read_with_duplicates(path)
            files[path.name] = corrected(rows, league, fixes)
        result = audit_rows(files, manifest, moment, fixes, duplicates)
        print(json.dumps(dict(result, manifest_sha256=hashlib.sha256(raw).hexdigest(),
                              manifest_bytes=len(raw)), sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError):
        print('{"status":"audit-withheld"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
