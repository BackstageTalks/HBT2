"""Read-only, evidence-bound period enrichment for regular-time HBT feed rows.

The raw feed is never rewritten. No file means no enrichment; malformed
manifests are ignored with a fixed, non-sensitive warning. This module has
no provider, prediction or publishing logic.
"""
from datetime import datetime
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
