"""Private, read-only consumer of daily inputs. No price requests or publication.

An enabled trial takes its minimum price from HBT_SHADOW_FLOOR. Changing
the floor mid-trial is rejected. Issuance stops after the observation window,
but subsequent calls keep settling the same cohort.
"""
from collections import defaultdict
from datetime import timedelta
import json
import math
import os
import random

import hbt
import hbt_offer as o
import hdb_update

WINDOW = timedelta(days=21)


def observation(event, quotes, at, side, book, odds):
    return max(hbt.utc(q["observed_utc"]) for q in quotes
               if q["bookmaker"] == book and
               o.books(event, [q], at).get(book, {}).get("1x2", {}).get(side) == odds)


def scan(trial, rows, fixtures, fresh, now):
    today = o.day_of(now)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    history, boards, models = defaultdict(list), defaultdict(list), {}
    played = {r["event_id"] for r in rows}
    taken = {p["event_id"] for p in trial["shadow"]}
    for r in rows:
        if r["start_utc"] < midnight:
            history[r["league"]].append(r)
    for q in fresh:
        if hbt.utc(q.get("book_start_utc") or q["start_utc"]) >= now + o.LEAD:
            boards[q["event_id"]].append(q)

    found = []
    for raw in fixtures:
        e = hbt.event(raw)
        key, league = e["event_id"], e["league"]
        if (key in played or key in taken or key not in boards or
                o.day_of(e["start_utc"]) != today or raw.get("phase") != "regular" or
                e["start_utc"] < now + o.LEAD or len(history[league]) < o.MIN_HISTORY):
            continue
        if league not in models:
            module = o.hbt_nations if league == o.hbt_nations.LEAGUE else o.v1
            models[league] = module.Model().fit(history[league], midnight)
        f = o.forecast(e, models[league], boards[key], now)
        if not f or not f["market"]:
            continue
        side = max(o.SIDES, key=f["probability"].get)
        book = f["market"]["bookmaker"][side]
        odds = f["market"]["odds"][side]
        seen = observation(e, boards[key], now, side, book, odds)
        if key in trial["last"] and seen <= hbt.utc(trial["last"][key]):
            continue
        trial["last"][key] = seen.isoformat()
        attempt = dict(event_id=key, issued_utc=now.isoformat(), observed_utc=seen.isoformat(),
                       side=side, probability=f["probability"][side], model=f["model"][side],
                       bookmaker=book, odds=odds, status="rejected")
        trial["attempts"].append(attempt)
        for p in o.candidates(f):
            if p["section"] == "TOP" and p["odds"] >= trial["floor"]:
                attempt["status"] = "limit"
                found.append((dict(p, observed_utc=seen.isoformat()), attempt))
    used = sum(p["day"] == str(today) for p in trial["shadow"])
    found.sort(key=lambda pair: (-pair[0]["rank"], pair[0]["event_id"]))
    for p, attempt in found[:max(0, o.TOP_MAX - used)]:
        attempt["status"] = "accepted"
        trial["shadow"].append(p)


def settle(picks, results, quotes, off, now):
    # Reuse correction, void and unit-profit rules. Capture close at kickoff
    # independently of the result, before old snapshots are rotated out.
    ledger = dict(o.empty(), picks=picks)
    done, _ = o.settle([r for r in results if r["start_utc"] < now], ledger, now, off=off)
    for p in done["picks"]:
        start = hbt.utc(p["start_utc"])
        if now < start or "close" in p:
            continue
        at = start - timedelta(seconds=1)
        later = [q for q in quotes if q["event_id"] == p["event_id"] and
                 hbt.utc(q["observed_utc"]) > hbt.utc(p["issued_utc"]) and
                 hbt.utc(q["observed_utc"]) < hbt.utc(q.get("book_start_utc") or q["start_utc"])]
        board, _ = o.market(dict(p, start_utc=start), later, at)
        if board:
            side = p["side"]
            p["close"] = dict(odds=board["odds"][side], bookmaker=board["bookmaker"][side],
                              probability=board["p"][side])
            p["close"]["observed_utc"] = observation(
                dict(p, start_utc=start), later, at, side, p["close"]["bookmaker"], p["close"]["odds"]
            ).isoformat()
            p["clv"] = p["odds"] * board["p"][side] - 1
            p.pop("clv_missing", None)
    return done["picks"]


def report(picks):
    done = [p for p in picks if p.get("result") in ("win", "loss")]
    out = dict(count=len(picks), settled=len(done), void=sum(p.get("result") == "void" for p in picks),
               closes=sum("clv" in p for p in done))
    for label, fn in (("hit_rate", lambda p: int(p["result"] == "win")),
                      ("yield", lambda p: p["profit"]), ("clv", lambda p: p.get("clv"))):
        groups = defaultdict(list)
        for p in done:
            value = fn(p)
            if value is not None:
                groups[p["day"]].append(value)
        days = [(sum(xs), len(xs)) for xs in groups.values()]
        if not days:
            continue

        def mean(sample):
            return sum(s for s, n in sample) / sum(n for s, n in sample)

        out[label] = mean(days)
        if len(days) > 1:
            rng = random.Random(0)
            samples = sorted(mean(rng.choices(days, k=len(days))) for _ in range(4000))
            out[label + "_day_ci95"] = [samples[100], samples[-101]]
    return out


def record(state, rows, fixtures, fresh, now, production, results, quotes, off):
    path = state / "research" / "top-shadow.json"
    floor = float(os.environ["HBT_SHADOW_FLOOR"])
    trial = json.loads(path.read_text(encoding="utf-8")) if path.exists() else dict(
        start=now.isoformat(), floor=floor, shadow=[], attempts=[], last={}, control=[])
    if not math.isfinite(floor) or floor <= o.TOP_ODDS or floor != trial["floor"]:
        raise ValueError("invalid trial floor")
    start = hbt.utc(trial["start"])
    if now < start + WINDOW:
        scan(trial, rows, fixtures, fresh, now)
    known = {p["event_id"] for p in trial["control"]}
    for p in production["picks"]:
        if (p["section"] == "TOP" and p["event_id"] not in known and
                start <= hbt.utc(p["issued_utc"]) < start + WINDOW):
            trial["control"].append({k: v for k, v in p.items() if k not in ("clv", "clv_missing")})
    for arm in ("control", "shadow"):
        trial[arm] = settle(trial[arm], results, quotes, off, now)
    if now >= start + WINDOW:
        trial["summary"] = {arm: report(trial[arm]) for arm in ("control", "shadow")}
    hdb_update.write(path, json.dumps(trial, allow_nan=False, sort_keys=True) + "\n")
