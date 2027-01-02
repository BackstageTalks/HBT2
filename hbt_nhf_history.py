"""Read-only, opt-in NHF historic model overlay. Never supplies settlement/fixtures.

The private manifest and raw archive must be pinned; no source calls, private
crosswalk in the code, or writes. A changed raw snapshot or conflicting event
withholds the entire overlay rather than changing existing history.
"""
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import os
import re

LEAGUE = "no-women"
SEASON = "2025"
REGULAR = 170
EXPECTED = 182
EXTRA = 12
TEAM_COUNT = 14
RAW_ROWS = 190
MANIFEST = "nhf-no-women-2025-candidates.json"
FLAG = "HBT_NHF_HISTORY"
PIN = "HBT_NHF_MANIFEST_SHA256"
FAILURE_NOTE = "NHF history: validation unavailable; no overlay"


class Rejected(ValueError):
    pass


def need(condition, reason):
    if not condition:
        raise Rejected(reason)


def utc(value):
    d = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    need(d.tzinfo is not None and d.utcoffset().total_seconds() == 0, "timestamp")
    return d


def score(s):
    need(isinstance(s, str) and re.fullmatch(r"\d{1,2}-\d{1,2}", s), "score")
    return tuple(map(int, s.split("-")))


def git_blob(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def _key(event):
    return (utc(event["start_utc"]), event["home_team_id"], event["away_team_id"])


def _collides(a, b):
    if b["league"] != LEAGUE:
        return False
    start, home, away = _key(a)
    bstart, bh, ba = _key(b)
    return start.date() == bstart.date() and bool({home, away} & {bh, ba})


def prepare(raw, manifest_bytes, pin, model_rows, fixtures, settlement, ledger, now):
    """Pure validation and candidate append. No mutation or I/O."""
    need(re.fullmatch(r"[0-9a-f]{64}", pin or "") and hashlib.sha256(manifest_bytes).hexdigest() == pin,
         "manifest hash")
    m = json.loads(manifest_bytes)
    need(m["schema"] == 1 and m["source_namespace"] == "nhf" and m["stage_only"] is True
         and m["league"] == LEAGUE and m["season"] == SEASON and m["expected_regular"] == EXPECTED
         and m["existing_regular"] == REGULAR and m["expected_playoff_count"] == RAW_ROWS - REGULAR,
         "manifest scope")
    need(m["source_url"] == "https://www.handball.no/system/kamper/turnering/?turnid=" + str(m["source_turnid"]),
         "source provenance")
    need(git_blob(raw) == m["source_blob"], "raw snapshot changed")
    archive = list(csv.DictReader(io.StringIO(raw.decode("utf-8"))))
    regular = [r for r in archive if r["week"] == ""]
    need(len(archive) == RAW_ROWS and len({r["id"] for r in archive}) == RAW_ROWS
         and len(regular) == REGULAR and all(r["status"] == "Finished" for r in regular), "archive cohort")
    pairs = {(r["home_id"], r["away_id"]) for r in regular}
    names = {}
    for r in regular:
        for side in ("home", "away"):
            names.setdefault(r[side + "_id"], set()).add(r[side])
    need(len(pairs) == REGULAR and len(names) == TEAM_COUNT, "league universe")
    # Validate the raw regular history really reached the runtime model input.
    by_id = {}
    for r in model_rows:
        event_id = r["event_id"]
        need(event_id not in by_id, "duplicate model event ID")
        by_id[event_id] = r
    for r in regular:
        entry = by_id.get("hh:" + r["id"])
        need(entry is not None and entry["league"] == LEAGUE and _key(entry) ==
             (utc(r["start_utc"]), LEAGUE + ":" + r["home_id"], LEAGUE + ":" + r["away_id"]),
             "missing or moved base history")
    seen = set()
    added = []
    candidates = []
    halves = 0
    issued_ids = {r["event_id"] for r in ledger["forecasts"] + ledger["picks"]}
    # Neither ledger nor the provider-facing fixture/settlement lists may be changed.
    live_ids = {r["event_id"] for r in fixtures + settlement}
    need(len(m["rows"]) == EXTRA, "candidate count")
    for r in m["rows"]:
        event_id = r["id"]
        need(re.fullmatch(r"nhf:[0-9]+", event_id) and event_id not in seen and event_id not in issued_ids
             and event_id not in live_ids, "candidate ID already issued, duplicated or live")
        seen.add(event_id)
        need(r["official"] == "https://www.handball.no/system/kamper/kamp/?matchid=" + event_id[4:]
             and r["status"] == "Finished" and r["evidence"] in (
                 "nhf", "nhf_cached+hux_time", "club_ft_ht+hux_id_time",
                 "club_ft+hux_id_time; held_secondary_ht"), "result provenance")
        home, away = r["home_id"], r["away_id"]
        need(home != away and r["home"] in names.get(home, ()) and r["away"] in names.get(away, ())
             and (home, away) not in pairs, "team crosswalk or regular pair")
        pairs.add((home, away))
        start = utc(r["start_utc"])
        need(datetime(2025, 7, 1, tzinfo=timezone.utc) <= start < datetime(2026, 7, 1, tzinfo=timezone.utc)
             and start < utc(now), "season or future")
        ft = score(r["score"])
        need(sum(ft) >= 30, "forfeit")
        if r["first"] or r["second"]:
            a, b = score(r["first"]), score(r["second"])
            need(tuple(x + y for x, y in zip(a, b)) == ft, "halftime mismatch")
            halves += 1
        e = dict(event_id=event_id, league=LEAGUE, start_utc=start,
                 home_team_id=LEAGUE + ":" + home, away_team_id=LEAGUE + ":" + away,
                 home_goals=ft[0], away_goals=ft[1])
        # A source replay of an identical staged record is a no-op. Other
        # IDs or unexpected prior values are always held, even if scores agree.
        prior = by_id.get(event_id)
        need(prior is None or prior == e, "prior event differs")
        need(not any(_collides(e, q) for q in model_rows + fixtures + settlement + candidates
                     if q["event_id"] != event_id), "existing match/team-day collision")
        # Even rows filtered out by the runtime feed parser must not overlap.
        need(not any(utc(q["start_utc"]).date() == start.date() and {home, away} &
                     {q["home_id"], q["away_id"]} for q in archive), "raw match/team-day collision")
        candidates.append(e)
        if prior is None:
            added.append(e)
    need(len(pairs) == EXPECTED and pairs == {(a, b) for a in names for b in names if a != b}
         and halves == 11, "incomplete season or unverified halves")
    return model_rows + sorted(added, key=lambda r: (r["start_utc"], r["event_id"])), len(added)


def load(state, model_rows, fixtures, settlement, ledger, now, environ=None):
    """Fail closed without leaking manifest contents; when off, no files read."""
    env = os.environ if environ is None else environ
    if env.get(FLAG) != "on":
        return model_rows, None
    try:
        merged, count = prepare((state / "feed" / (LEAGUE + "-" + SEASON + ".csv")).read_bytes(),
                                (state / "research" / MANIFEST).read_bytes(),
                                env.get(PIN, ""), model_rows, fixtures, settlement, ledger, now)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return model_rows, FAILURE_NOTE
    return merged, f"NHF history: {count} historical model results"
