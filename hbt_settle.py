"""Results-only settlement: official public scores, cached feed, existing issued ledger.

No new odds, reservation or offer. No publication here.
python -m hbt_settle --state state            by hand: official pages and the feed files already stored
python -m hbt_settle --state state --evening  every half hour: nothing is read until an issued pick should be over; then only the
                                              source of that pick, at most EVENING_CALLS requests to the results feed
The workflow must explicitly opt in and use the same private state writer lock as daily.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import hbt
import hbt_feed
import hbt_nations
import hbt_offer
import hdb_update
from hbt_runtime import private_path, require_private_config


OVER = timedelta(minutes=80)        # a match without extra time is over about 90 minutes after its start
GIVE_UP = timedelta(hours=8)        # later the daily run looks for the result
EVENING_CALLS = 4
OFFICIAL = set(hdb_update.SOURCES)     # these results come from the pages of the leagues, the others from the feed


def waiting(ledger, now):
    """Issued picks without a result whose match should be over by now."""
    return [p for p in ledger["picks"] if "result" not in p and OVER <= now - hbt.utc(p["start_utc"]) <= GIVE_UP]


def evening(state, now, opener=None, clock=None):
    """One look for new results, or None when no pick waits for one."""
    due = waiting(load(state / "ledger.json"), now)
    if not due:
        return None
    feed, problem = [p for p in due if p["league"] not in OFFICIAL], None
    if feed:
        key = os.environ.get("RAPIDAPI_KEY", "").strip()
        days = sorted({hbt.utc(p["start_utc"]).date() for p in feed})
        problem = hbt_feed.run(state / "feed", key, now, EVENING_CALLS, opener=opener, days=days)["problem"] if key else "feed: no RAPIDAPI_KEY"
    pages = {p["league"] for p in due} & OFFICIAL
    report = run(state, now, update=bool(pages), clock=clock, only=pages)
    return dict(report, feed_problem=problem)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def refresh(state, target, only=()):
    """Refresh only the five official sites (or some of them) in a temporary state; never call the paid feed."""
    require_private_config()
    scores = target / "scores.csv"
    fixtures = target / "fixtures.json"
    shutil.copyfile(state / "scores.csv", scores)
    shutil.copyfile(state / "fixtures.json", fixtures)
    env = dict(os.environ)
    for key in ("SPORT_DATA_TOKEN", "PULSE_HBTBT", "RAPIDAPI_KEY"):
        env.pop(key, None)
    proc = subprocess.run([sys.executable, "-m", "hdb_update", "--scores", str(scores), "--teams",
                           str(private_path("teams.json")), "--fixtures", str(fixtures), *(x for league in sorted(only) for x in ("--only", league))],
                          env=env, capture_output=True, text=True, timeout=900)
    if proc.returncode not in (0, 1):
        raise ValueError("official result refresh crashed")
    report = json.loads(proc.stdout)
    if not isinstance(report, dict) or not all(isinstance(report.get(k), list) for k in ("failed", "problems")):
        raise ValueError("invalid official result report")
    if proc.returncode and not (report["failed"] or report["problems"]):
        raise ValueError("inconsistent official result refresh status")
    return scores, report


def run(state, now, update=True, clock=None, only=()):
    """Only final results can affect the ledger. Missing/cancelled events stay pending in this mode."""
    before = hbt.scores(state / "scores.csv")
    ledger = load(state / "ledger.json")
    quotes = load(state / "quotes.json")
    if ledger.get("version") != hbt_offer.VERSION or not all(isinstance(ledger.get(k), list) for k in ("forecasts", "picks")):
        raise ValueError("invalid issued ledger")
    if not isinstance(quotes, list):
        raise ValueError("invalid stored prices")
    with tempfile.TemporaryDirectory() as folder:
        if update:
            scores, source = refresh(state, Path(folder), only)
            rows = hbt.scores(scores)
        else:
            scores, source, rows = None, {"failed": [], "problems": []}, before
        # The existing official importer may correct a recent result under its own rules,
        # but cannot drop a historical match or replace its identity.
        exact = {r["event_id"]: r for r in rows}
        if any(r["event_id"] not in exact or any(exact[r["event_id"]][k] != r[k] for k in hbt.FIELDS[:5]) for r in before):
            raise ValueError("official refresh changed a stored match identity")
        now = clock() if clock else now
        cached = []
        hbt_feed.load(state / "feed", now, cached)
        cached, _ = hbt_nations.join(cached, [])
        rows = rows + cached
        if len({r["event_id"] for r in rows}) != len(rows):
            raise ValueError("duplicate final result identity")
        settled, stats = hbt_offer.settle(rows, ledger, now, quotes, verified_only=True)
        # No missing-result void, new forecast, pick, or price is allowed here.
        if any(len(settled[k]) != len(ledger[k]) for k in ("picks", "forecasts")):
            raise ValueError("results-only run changed the offer size")
        frozen = {"score", "result", "settled_utc", "profit", "clv", "clv_missing", "corrected"}
        for k in ("picks", "forecasts"):
            for old, new in zip(ledger[k], settled[k]):
                if {x:v for x,v in old.items() if x not in frozen} != {x:v for x,v in new.items() if x not in frozen}:
                    raise ValueError("results-only run changed an issued field")
        newly = {k:sum("result" not in a and "result" in b for a,b in zip(ledger[k], settled[k])) for k in ("picks", "forecasts")}
        report = {"run_utc":now.isoformat(), "mode":"settlement_only", "newly_settled":newly, "changed":settled != ledger,
                  "official_failures":source["failed"], "official_problems":source["problems"], **stats}
        # No fixture, fee-counter, feed, team or quote file is written. Stage result files only.
        if scores and scores.read_bytes() != (state / "scores.csv").read_bytes():
            hdb_update.write(state / "scores.csv", scores.read_text(encoding="utf-8"))
        if settled != ledger:
            hbt_offer.save(state / "ledger.json", settled)
        hdb_update.write(state / "settlement-report.json", json.dumps(report, indent=1, ensure_ascii=False, allow_nan=False) + "\n")
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--evening", action="store_true")
    args = parser.parse_args()
    require_private_config()
    for name in ("scores.csv", "fixtures.json", "ledger.json", "quotes.json", "teams.json", "usage.json"):
        if not (args.state / name).is_file() or (args.state / name).is_symlink():
            raise SystemExit("required private state missing; no requests")
    clock = lambda: datetime.now(timezone.utc)
    if args.evening:
        report = evening(args.state, clock(), clock=clock)
        problem = bool(report and report["feed_problem"])       # a match still being played is no problem; the daily run reports the rest
        if report and os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                out.write("looked=true\n" + ("new=true\n" if report["changed"] else ""))       # a corrected result too
        return 2 if problem else 0
    report = run(args.state, clock(), clock=clock)
    problem = bool(report["official_failures"] or report["official_problems"] or report["late"])
    print(json.dumps({"time":report["run_utc"], "counts":report["newly_settled"], "status":"problem" if problem else "ok"}))
    return 2 if problem else 0


if __name__ == "__main__":
    raise SystemExit(main())
