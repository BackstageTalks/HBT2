"""Manual results-only settlement: official public scores, cached feed, existing issued ledger.

No new odds, provider feed calls, reservation or offer. No publication here.
The workflow must explicitly opt in and use the same private state writer lock as daily.
"""
import argparse
from datetime import datetime, timezone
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


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def refresh(state, target):
    """Refresh only the five official sites in a temporary state; never call the paid feed."""
    require_private_config()
    scores = target / "scores.csv"
    fixtures = target / "fixtures.json"
    shutil.copyfile(state / "scores.csv", scores)
    shutil.copyfile(state / "fixtures.json", fixtures)
    env = dict(os.environ)
    for key in ("SPORT_DATA_TOKEN", "PULSE_HBTBT", "RAPIDAPI_KEY"):
        env.pop(key, None)
    proc = subprocess.run([sys.executable, "-m", "hdb_update", "--scores", str(scores), "--teams",
                           str(private_path("teams.json")), "--fixtures", str(fixtures)],
                          env=env, capture_output=True, text=True, timeout=900)
    if proc.returncode not in (0, 1):
        raise ValueError("official result refresh crashed")
    report = json.loads(proc.stdout)
    if not isinstance(report, dict) or not all(isinstance(report.get(k), list) for k in ("failed", "problems")):
        raise ValueError("invalid official result report")
    if proc.returncode and not (report["failed"] or report["problems"]):
        raise ValueError("inconsistent official result refresh status")
    return scores, report


def run(state, now, update=True, clock=None):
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
            scores, source = refresh(state, Path(folder))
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
        report = {"run_utc":now.isoformat(), "mode":"settlement_only", "newly_settled":newly,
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
    args = parser.parse_args()
    require_private_config()
    for name in ("scores.csv", "fixtures.json", "ledger.json", "quotes.json", "teams.json", "usage.json"):
        if not (args.state / name).is_file() or (args.state / name).is_symlink():
            raise SystemExit("required private state missing; no requests")
    report = run(args.state, datetime.now(timezone.utc), clock=lambda: datetime.now(timezone.utc))
    problem = bool(report["official_failures"] or report["official_problems"] or report["late"])
    print(json.dumps({"time":report["run_utc"], "counts":report["newly_settled"], "status":"problem" if problem else "ok"}))
    return 2 if problem else 0


if __name__ == "__main__":
    raise SystemExit(main())
