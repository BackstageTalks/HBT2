"""Hidden daily offer and settlement for HBT V2. No network, no publication.

python -m hbt_offer offer  --scores hdb.csv --fixtures f.json --quotes q.json --ledger ledger.json
python -m hbt_offer settle --scores hdb.csv --ledger ledger.json [--quotes q.json]

The ledger only grows: an issued pick is never changed, settling adds a result.
Rules are held constant across the repository split.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
from statistics import NormalDist, median
from zoneinfo import ZoneInfo

import hbt
import hbt_sk
import hbt_model as v1
import hbt_nations
from hbt_feed import MIN_HISTORY
from hbt_runtime import CONFIG, require_private_config

VERSION = "hbt-offer-v4"
LOCAL = ZoneInfo("Europe/Bratislava")
SIDES = ("home", "draw", "away")
MODEL_POWER, MARKET_POWER = CONFIG["offer"]["model_power"], CONFIG["offer"]["market_power"]
MIN_GAMES = 1           # the model knows how weak and uncertain a newcomer is
SECTIONS = ("TOP", "GOALS")      # GOALS is U/O on the web
TOP_SURE, TOP_ODDS = 0.60, 1.20 # TOP: the favourite of model and market together, at a price
FAIR = 1.0                      # that the model itself finds worth it: model x odds
TOP_MAX = 10
GOALS_WEIGHT = CONFIG["offer"]["goals_weight"]
GOALS_GAP = CONFIG["offer"]["goals_gap"]
GOALS_SURE, GOALS_MAX = 0.54, 5
PROOF = 200             # settled picks or matches before a section counts as proven
LATE = timedelta(days=2)
MOVED = timedelta(hours=36)
LEAD = timedelta(minutes=10)     # a new pick must reach the web before the match starts
FINAL = timedelta(days=14)       # until then a corrected result counts; a match without a result is void after it


def empty():
    return {"version": VERSION, "published": False, "forecasts": [], "picks": []}


def day_of(when):
    return when.astimezone(LOCAL).date()


def books(e, quotes, as_of, observed=None):
    """Newest valid board of every bookmaker, usable at as_of."""
    newest = {}
    strict = hbt_sk.enabled()
    for q in quotes:
        if not isinstance(q, dict) or q.get("event_id") != e["event_id"]:
            continue
        # A cached receipt must still be internally consistent after switching back.
        has_receipt = "sk_source" in q
        if (strict or has_receipt) and not hbt_sk.verified(q):
            continue
        board, _ = hbt.validated_quotes(e, q, as_of)
        if board:
            seen = hbt.utc(q["observed_utc"])
            name = key = q["bookmaker"]
            # Cached SK receipts can outlive a rollback. One endpoint still gets one vote.
            if not strict and has_receipt:
                key = hbt_sk.LEGACY_NAMES[q["sk_source"]["endpoint"]]
            if key not in newest or seen > newest[key][0]:
                newest[key] = (seen, name, board)
    if observed is not None:
        observed.update({name: seen.isoformat() for seen, name, _ in newest.values()})
    return {name: board for _, name, board in newest.values()}


def no_vig(prices):
    raw = {s: 1 / p for s, p in prices.items()}
    whole = sum(raw.values())
    return {s: x / whole for s, x in raw.items()} if 1 <= whole <= 1.25 else None


def consensus(boards, sides):
    """Median no-vig probability, and per side a real middle price (lower of two)."""
    good = {b: p for b, p in boards.items() if no_vig(p)}
    if not good:
        return None
    mid = {s: median(no_vig(p)[s] for p in good.values()) for s in sides}
    whole = sum(mid.values())
    price = {}
    for s in sides:
        ranked = sorted((p[s], b) for b, p in good.items())
        price[s] = ranked[(len(ranked) - 1) // 2]
    return {"p": {s: x / whole for s, x in mid.items()}, "books": len(good),
            "odds": {s: price[s][0] for s in sides}, "bookmaker": {s: price[s][1] for s in sides}}


def market(e, quotes, as_of, only_line=None):
    """only_line: the goal line of an issued pick, whatever line is most common later."""
    observed = {}
    boards = books(e, quotes, as_of, observed)
    winner = consensus({b: x["1x2"] for b, x in boards.items() if "1x2" in x}, SIDES)
    lines = {}
    for b, x in boards.items():
        t = x.get("total")
        if t and not float(t["line"]).is_integer() and only_line in (None, float(t["line"])):
            lines.setdefault(float(t["line"]), {})[b] = {s: t[s] for s in ("over", "under")}
    goals = None
    if lines:  # the line most bookmakers use, then the most balanced one
        def rank(line):
            c = consensus(lines[line], ("over", "under"))
            return (c is None, -(c or {"books": 0})["books"], abs((c or {"p": {"over": 0}})["p"]["over"] - .5), line)
        line = min(lines, key=rank)
        goals = consensus(lines[line], ("over", "under"))
        if goals:
            goals["line"] = line
    for board in (winner, goals):
        if board:
            board["observed_utc"] = {s: observed[b] for s, b in board["bookmaker"].items()}
    return winner, goals


def pool(model, market):
    raw = {s: model[s] ** MODEL_POWER * market[s] ** MARKET_POWER for s in SIDES}
    whole = sum(raw.values())
    return {s: x / whole for s, x in raw.items()}


def forecast(e, model, quotes, as_of):
    p = model.predict(e["home_team_id"], e["away_team_id"])
    if p["games"] < MIN_GAMES:
        return None
    mine = v1.outcomes(p)
    winner, goals = market(e, quotes, as_of)
    goals = None if e["league"] == hbt_nations.LEAGUE else goals
    used = pool(mine, winner["p"]) if winner else mine
    row = {k: e[k] for k in hbt.FIELDS[1:5]}
    row.update(event_id=e["event_id"], start_utc=e["start_utc"].isoformat(), issued_utc=as_of.isoformat(),
               day=str(day_of(e["start_utc"])), history_games=p["games"], model_version=v1.VERSION, basis="blend" if winner else "model",
               model=mine, probability=used, market=winner, margin=p["margin"], total=p["total"], goals=goals)
    if goals:
        expected = goals["line"] + p["total_sd"] * NormalDist().inv_cdf(goals["p"]["over"])     # what the prices expect
        row["goals_gap"] = p["total"] - expected
        row["goals_model"] = v1.totals(dict(p, total=expected + GOALS_WEIGHT * row["goals_gap"]), goals["line"])
    return row


def candidates(f):
    """Picks one forecast qualifies for, before the daily limits."""
    side, w = max(SIDES, key=f["probability"].get), f["market"]
    base = {k: f[k] for k in ("event_id", "league", "start_utc", "home_team_id", "away_team_id", "day", "issued_utc", "basis")}

    def pick(section, side, p, board, rank, **more):
        return dict(base, section=section, side=side, probability=p, rank=rank,
                    model_version=f.get("model_version"), selection_rule=VERSION,
                    history_games=f.get("history_games"),
                    observed_utc=(board or {}).get("observed_utc", {}).get(side),
                    odds=board["odds"][side] if board else None,
                    bookmaker=board["bookmaker"][side] if board else None, **more)
    out = []
    if w and side != "draw" and f["probability"][side] >= TOP_SURE and w["odds"][side] >= TOP_ODDS \
            and f["model"][side] * w["odds"][side] >= FAIR:
        out.append(pick("TOP", side, f["probability"][side], w, f["probability"][side]))
    if f["goals"]:
        g = f["goals_model"]
        s = max(("over", "under"), key=g.get)
        if abs(f["goals_gap"]) <= GOALS_GAP and g[s] >= GOALS_SURE and g[s] * f["goals"]["odds"][s] >= FAIR:
            out.append(pick("GOALS", s, g[s], f["goals"], g[s], line=f["goals"]["line"]))
    return out


def offer(rows, fixtures, quotes, as_of, ledger=None):
    """Add today's not yet started matches. A second run only adds, never changes."""
    ledger = json.loads(json.dumps(ledger or empty()))
    if ledger["version"] != VERSION:
        raise ValueError("unknown ledger version")
    today, start = day_of(as_of), datetime(as_of.year, as_of.month, as_of.day, tzinfo=timezone.utc)
    history, models, skipped = {}, {}, {}
    for r in rows:
        if r["start_utc"] < start:
            history.setdefault(r["league"], []).append(r)
    played = {r["event_id"] for r in rows}
    known = {}      # what each match has already been judged on: "winner" by the model or with prices, "goals"
    for f in ledger["forecasts"]:
        known.setdefault(f["event_id"], set()).update({f["basis"]} | ({"goals"} if f["goals"] else set()))
    taken = {(p["event_id"], p["section"]) for p in ledger["picks"]}
    found = []
    quotes = [q for q in quotes if isinstance(q, dict) and "start_utc" in q and hbt.utc(q.get("book_start_utc") or q["start_utc"]) > as_of + LEAD]

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1
    unique = set()
    for raw in fixtures:
        e = hbt.event(raw)
        if e["event_id"] in unique:
            raise ValueError(f"duplicate fixture: {e['event_id']}")
        unique.add(e["event_id"])
        if e["league"] == hbt_nations.LEAGUE and os.environ.get("HBT_WC_ISSUE") != "on":
            skip("wc_issue_disabled")
        elif day_of(e["start_utc"]) != today:
            skip("another_day")
        elif e["start_utc"] <= as_of + LEAD or e["event_id"] in played:
            skip("started_or_played")
        elif raw.get("phase") != "regular":
            skip("not_regular_season")
        elif len(history.get(e["league"], ())) < MIN_HISTORY:
            skip("no_league_history")
        else:
            if e["league"] not in models:
                models[e["league"]] = (hbt_nations if e["league"] == hbt_nations.LEAGUE else v1).Model().fit(history[e["league"]], start)
            f = forecast(e, models[e["league"]], quotes, as_of)
            if f is None:
                skip("team_with_few_games")
                continue
            before = known.get(f["event_id"], set())
            sections = set()
            if f["basis"] == "blend" and "blend" not in before:
                sections.add("TOP")
            if f["goals"] and "goals" not in before:
                sections.add("GOALS")
            if before and not sections:
                skip("already_forecast")
                continue
            ledger["forecasts"].append(f)
            found += [c for c in candidates(f) if c["section"] in sections]
    for section, limit in (("TOP", TOP_MAX), ("GOALS", GOALS_MAX)):
        used = sum(p["section"] == section and p["day"] == str(today) for p in ledger["picks"])
        ranked = sorted((p for p in found if p["section"] == section and (p["event_id"], section) not in taken),
                        key=lambda p: (-p["rank"], p["event_id"]))
        ledger["picks"] += ranked[:max(0, limit - used)]
    return ledger, {"day": str(today), "skipped": skipped,
                    "picks_today": {s: sum(p["section"] == s and p["day"] == str(today) for p in ledger["picks"])
                                    for s in SECTIONS}}


def settle(rows, ledger, as_of, quotes=(), off=(), *, verified_only=False):
    """Add regulation-time results. A result its source corrects within FINAL is counted again;
    the pick, its price and its closing price stay. off: matches called off by their league.
    verified_only: leave missing or future results pending; only a verified final may settle."""
    ledger = json.loads(json.dumps(ledger))
    if ledger["version"] != VERSION:
        raise ValueError("unknown ledger version")
    results, late = {r["event_id"]: r for r in rows}, set()
    for x in ledger["forecasts"] + ledger["picks"]:
        planned, r = hbt.utc(x["start_utc"]), results.get(x["event_id"])
        if verified_only:
            if r is None or r["start_utc"] >= as_of:
                if "result" not in x and as_of - planned > LATE:
                    late.add(x["event_id"])
                continue
            if r["league"] != x["league"]:
                raise ValueError("result from a different league")
        if "result" in x:
            same = r and x.get("score") == [r["home_goals"], r["away_goals"]] and (abs(r["start_utc"] - planned) > MOVED) == (x["result"] == "void")
            if r is None or same or as_of - planned > FINAL:
                continue
            x.setdefault("corrected", []).append({"score": x.get("score"), "result": x.pop("result"), "until_utc": as_of.isoformat()})
            x.pop("profit", None)
        if r is None:
            if x["event_id"] in off and as_of > planned or as_of - planned > FINAL:
                x["result"], x["settled_utc"] = "void", as_of.isoformat()
            elif as_of - planned > LATE:
                late.add(x["event_id"])
            continue
        if (r["home_team_id"], r["away_team_id"]) != (x["home_team_id"], x["away_team_id"]):
            raise ValueError(f"result of other teams: {x['event_id']}")
        hg, ag = r["home_goals"], r["away_goals"]
        x["score"], x["settled_utc"] = [hg, ag], as_of.isoformat()
        if abs(r["start_utc"] - planned) > MOVED:
            x["result"] = "void"
            continue
        won = "home" if hg > ag else "away" if hg < ag else "draw"
        if "section" not in x:
            x["result"] = won
            continue
        if x["section"] == "GOALS":
            won = "over" if hg + ag > x["line"] else "under"
        x["result"] = "win" if x["side"] == won else "loss"
        x["profit"] = x["odds"] - 1 if x["result"] == "win" else -1.0
        if "clv" in x or "clv_missing" in x:
            continue
        e = dict(x, start_utc=planned)
        winner, goals = market(e, quotes, planned - timedelta(seconds=1), x.get("line"))
        close = goals if x["section"] == "GOALS" else winner
        if close:
            x["clv"] = x["odds"] * close["p"][x["side"]] - 1
        else:
            x["clv_missing"] = "no_closing_price_of_this_line" if x["section"] == "GOALS" else "no_closing_price"
    return ledger, {"late": sorted(late), "alarm": bool(late), **summary(ledger)}


def summary(ledger):
    out = {}
    for s in SECTIONS:
        done = [p for p in ledger["picks"] if p["section"] == s and p.get("result") in ("win", "loss")]
        row = {"settled": len(done), "wins": sum(p["result"] == "win" for p in done)}
        if done:
            row["hit_rate"] = row["wins"] / len(done)
            row["expected"] = sum(p["probability"] for p in done) / len(done)
        if done:
            row["roi"] = sum(p["profit"] for p in done) / len(done)
            clv = [p["clv"] for p in done if "clv" in p]
            row["clv"], row["clv_picks"] = sum(clv) / len(clv) if clv else None, len(clv)
        out[s] = row
    # A match forecast twice (prices or goals came later) counts once: the first complete record.
    first, goals = {}, {}
    for f in ledger["forecasts"]:
        if f.get("result") in SIDES:
            if f["basis"] == "blend":
                first.setdefault(f["event_id"], f)
            if f["goals"]:
                goals.setdefault(f["event_id"], f)
    done, loss = list(first.values()), {}
    if done:
        loss = {n: sum(-math.log(max(1e-12, p(f)[f["result"]])) for f in done) / len(done) for n, p in
                (("model", lambda f: f["model"]), ("market", lambda f: f["market"]["p"]),
                 ("blend", lambda f: f["probability"]))}
    paired = {"matches": len(goals)}
    if goals:   # the same matches and the same stored half line for both
        def side(f):
            return "over" if sum(f["score"]) > f["goals"]["line"] else "under"
        for name, p in (("model", lambda f: f["goals_model"]), ("market", lambda f: f["goals"]["p"])):
            paired[name] = sum(-math.log(max(1e-12, p(f)[side(f)])) for f in goals.values()) / len(goals)
    return {"sections": out, "priced_matches": len(done), "log_loss": loss, "goals_log_loss": paired}


def proven(report):
    """Sections with 200 good results behind them. Information for the owner; it hides nothing."""
    ok, s, g = [], report["sections"], report["goals_log_loss"]
    if s["TOP"]["settled"] >= PROOF and s["TOP"]["roi"] > 0 and s["TOP"]["clv_picks"] >= PROOF / 2 and s["TOP"]["clv"] > 0:
        ok.append("TOP")
    goals = report["sections"].get("GOALS", {})
    if (g["matches"] >= PROOF and g["model"] < g["market"]
            and goals.get("settled", 0) >= PROOF and goals.get("roi", 0) > 0
            and goals.get("clv_picks", 0) >= PROOF / 2 and goals.get("clv", 0) > 0):
        ok.append("GOALS")
    return ok


def save(path, ledger):
    """Replace the file only when the new one is completely written."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(ledger, indent=1, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def main():
    require_private_config()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("offer", "settle"))
    for name in ("scores", "ledger"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--quotes", type=Path)
    parser.add_argument("--as-of", type=hbt.utc)
    a = parser.parse_args()
    if a.command == "offer" and not a.fixtures:
        parser.error("offer needs --fixtures")
    as_of = a.as_of or datetime.now(timezone.utc)
    rows = hbt.scores(a.scores)
    quotes = json.loads(a.quotes.read_text(encoding="utf-8")) if a.quotes else []
    ledger = json.loads(a.ledger.read_text(encoding="utf-8")) if a.ledger.exists() else empty()
    if a.command == "offer":
        ledger, report = offer(rows, json.loads(a.fixtures.read_text(encoding="utf-8")), quotes, as_of, ledger)
    else:
        ledger, report = settle(rows, ledger, as_of, quotes)
    save(a.ledger, ledger)
    print(json.dumps(report, indent=2))
    return 1 if report.get("alarm") else 0


if __name__ == "__main__":
    raise SystemExit(main())
