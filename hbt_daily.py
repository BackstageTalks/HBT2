"""One daily run over the state folder: results, fixtures, prices, offer, settlement. Safe to repeat.

python -m hbt_daily --state state [--no-odds]

Five leagues come from their official pages (scores.csv, fixtures.json), the others from feed/ (hbt_feed.py).
Files: scores.csv, fixtures.json, feed/, teams.json, quotes.json (three days), usage.json, ledger.json, report.json.
Nothing is published here; hbt_display.py does that. Exit code 1 means the run is saved but needs a look.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import hbt
import hbt_feed
import hbt_nations
import hbt_offer
import hbt_pulse
from hbt_pulse_budget import research_reserved
import hdb_update
from hbt_runtime import private_path, require_private_config


def load(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save(path, data):
    hdb_update.write(path, json.dumps(data, indent=1, ensure_ascii=False, allow_nan=False) + "\n")


def run(state, teams, now, odds=True, update=True, opener=None, keep_usage=None, clock=None, pause=time.sleep):
    """clock: the time after the prices were read; reading them takes minutes."""
    ledger = load(state / "ledger.json", hbt_offer.empty())
    if ledger.get("version") == "hbt-offer-v3":
        # v4 changes new offers only. Preserve every issued record and correction.
        ledger = dict(ledger, version="hbt-offer-v4")
    if ledger.get("version") != hbt_offer.VERSION:
        raise ValueError("unknown ledger version")
    if not all(isinstance(ledger.get(k), list) for k in ("forecasts", "picks")):
        raise ValueError("invalid ledger records")
    scores, notes, look, info = state / "scores.csv", [], [], []      # notes: a second run may help; look: only a person
    if update:
        require_private_config()
        done = subprocess.run([sys.executable, "-m", "hdb_update", "--scores", str(scores), "--teams", str(private_path("teams.json")),
                               "--fixtures", str(state / "fixtures.json")], capture_output=True, text=True, timeout=900)
        try:
            answer = json.loads(done.stdout)
            look += answer["problems"] + answer["failed"]
            if len(answer["failed"]) == len(hdb_update.SOURCES):
                notes.append("results: no official source answered")
        except (ValueError, KeyError):
            notes.append("results: " + (done.stderr.strip().splitlines() or ["no output"])[-1][:200])
        key = os.environ.get("RAPIDAPI_KEY", "").strip()
        feed = hbt_feed.run(state / "feed", key, now, pause=pause) if key else {"problem": "feed: no RAPIDAPI_KEY"}
        info += feed.get("report", [])
        notes += [feed["problem"]] if feed["problem"] else []
    rows, fixtures = hbt.scores(scores), load(state / "fixtures.json", [])
    settlement = []
    more_rows, more_fixtures, more_teams, off = hbt_feed.load(state / "feed", now, settlement)
    nations, national = hbt_nations.history()
    more_rows, more_fixtures = hbt_nations.join(more_rows, more_fixtures)
    settlement, _ = hbt_nations.join(settlement, [])
    settlement = rows + nations + settlement
    rows, fixtures, teams = rows + nations + more_rows, fixtures + more_fixtures, {**teams, **national, **more_teams}
    names = load(private_path("names.json"), {"teams": {}})["teams"]        # the bookmakers' spellings, proved by results
    for team, spellings in names.items():
        if team in teams:
            teams[team] = dict(teams[team], aliases=sorted({*teams[team]["aliases"], *spellings}))
    save(state / "teams.json", teams)
    quotes = [q for q in load(state / "quotes.json", []) if now - hbt.utc(q["observed_utc"]) < timedelta(days=3)]
    fresh = []      # only prices read now may make a pick; the stored ones serve as closing prices
    if odds:
        def usage_saved(usage):
            save(state / "usage.json", usage)
            if keep_usage:
                keep_usage()
        fresh, _, more, prices = hbt_pulse.collect(fixtures, teams, load(state / "usage.json", {}), usage_saved, now if clock is None else None, opener, pause,
                                                    lambda day: research_reserved(state, day))
        fixtures, fresh = hbt_nations.retime(fixtures, fresh)
        known = {(q["event_id"], q["bookmaker"], q["observed_utc"]) for q in quotes}
        quotes += [q for q in fresh if (q["event_id"], q["bookmaker"], q["observed_utc"]) not in known]
        notes += more
        info += prices
        save(state / "quotes.json", quotes)
    now = clock() if clock else now
    ledger, settled = hbt_offer.settle(settlement, ledger, now, quotes, off)
    ledger, offered = hbt_offer.offer(rows, fixtures, fresh, now, ledger)
    save(state / "ledger.json", ledger)
    ahead = {f["event_id"] for f in fixtures if hbt.utc(f["start_utc"]) > now}
    late = [x for x in settled["late"] if x not in ahead]       # a postponed match is not a missing result
    look += [f"no result for {x}" for x in late]
    report = {"run_utc": now.isoformat(), "day": offered["day"], "picks_today": offered["picks_today"], "skipped": offered["skipped"],
              "proven": hbt_offer.proven(settled), "notes": notes, "look": look, "info": info,
              **{k: settled[k] for k in ("sections", "priced_matches", "log_loss", "goals_log_loss")}}
    from hbt_quality import audit
    persisted = load(state / "ledger.json", {})
    if persisted != json.loads(json.dumps(ledger, allow_nan=False)):
        raise ValueError("ledger readback mismatch")
    report["quality"] = audit(persisted, report, hbt_nations.LEAGUE)
    save(state / "report.json", report)
    if os.environ.get("HBT_SHADOW") == "on":
        try:
            import hbt_top_shadow
            hbt_top_shadow.record(state, rows, fixtures, fresh, now, ledger, settlement, quotes, off)
        except Exception:
            # An optional experiment must never affect publication or expose inputs.
            print("Private TOP research unavailable", file=sys.stderr)
    return report


def signal_reserve(report):
    if os.getenv("GITHUB_OUTPUT") and any(
            msg.startswith(("prices: insufficient monthly headroom", "prices: monthly limit"))
            for msg in report["info"] + report["notes"] if isinstance(msg, str)):
        try:
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print("low_reserve=true", file=output)
        except OSError:
            return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--no-odds", action="store_true")
    parser.add_argument("--keep-usage", help="command that stores usage.json before a paid call")
    a = parser.parse_args()
    require_private_config()
    for path in ("scores.csv", "fixtures.json", "ledger.json", "usage.json", "quotes.json", "teams.json"):
        if not (a.state / path).is_file():
            raise SystemExit("Required state missing; no requests")
    for path in ("teams.json", "names.json", "data/nations.csv"):
        if not private_path(path).is_file():
            raise SystemExit("Required private input missing; no requests")
    if not a.no_odds and not a.keep_usage:
        raise SystemExit("Price reservation callback required; no requests")
    # The data token is only passed to the reservation command, never to provider subprocesses.
    state_token = os.environ.pop("SPORT_DATA_TOKEN", None)
    if a.keep_usage and not state_token:
        raise SystemExit("Private state token unavailable; no requests")
    keep = (lambda: subprocess.run(a.keep_usage, shell=True, check=True,
                                   env=dict(os.environ, SPORT_DATA_TOKEN=state_token))) if a.keep_usage else None
    report = run(a.state, load(private_path("teams.json"), {}), datetime.now(timezone.utc), odds=not a.no_odds, keep_usage=keep,
                 clock=lambda: datetime.now(timezone.utc))
    if report["quality"]["alerts"] and os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print("quality_warning=true", file=output)
    if not signal_reserve(report):
        return 2  # save state, report a problem
    print(json.dumps({"time": report["run_utc"], "counts": report["picks_today"],
                      "status": "problem" if report["notes"] else "ok"}))
    return 2 if report["notes"] else 0        # 1 is a crash: then nothing is sent to the web


if __name__ == "__main__":
    raise SystemExit(main())
