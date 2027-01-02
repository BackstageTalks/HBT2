"""Aggregate private evidence only. No changes to ranking or eligibility."""
from collections import defaultdict
from math import log


def history_band(games):
    if games is None:
        return "unknown"
    return "1-4" if games < 5 else "5-14" if games < 15 else "15+"


def audit(ledger, report, nations):
    first = {}
    today = []
    for f in ledger["forecasts"]:
        if f["day"] == report["day"]:
            today.append(f)
        if f.get("result") in ("home", "draw", "away") and f.get("market"):
            first.setdefault(f["event_id"], f)
    groups = defaultdict(list)
    for f in first.values():
        groups[(f["league"], history_band(f.get("history_games")))].append(f)
    paired = []
    for (league, band), rows in sorted(groups.items()):
        def loss(key, rows=rows):
            def prob(f):
                return f["market"]["p"] if key == "market" else f[key]
            return sum(-log(max(1e-12, prob(f)[f["result"]])) for f in rows) / len(rows)
        paired.append(dict(league=league, history=band, n=len(rows), model=loss("model"),
                           market=loss("market"), blend=loss("probability")))
    alerts = []
    if report["notes"] or report["look"]:
        alerts.append("source_or_settlement")
    if sum(report["picks_today"].values()):
        reason = "issued"
    elif today:
        reason = "filtered" if any(f.get("market") or f.get("goals") for f in today) else "unpriced"
    elif set(report["skipped"]) - {"another_day", "wc_issue_disabled"}:
        reason = "no_eligible_forecast"
    else:
        reason = "no_observed_slate"
    if reason != "issued":
        alerts.append("zero_" + reason)
    settled = [p for p in ledger["picks"] if p.get("result") in ("win", "loss")]
    stricter = [p for p in settled if p["section"] == "TOP" and p.get("odds")
                and p["probability"] * p["odds"] > 1]
    return dict(alerts=alerts, day_state=reason, paired=paired,
                winner_coverage=winner_coverage(ledger, nations),
                nations_paired=sum(f["league"] == nations for f in first.values()),
                priced_today=len({f["event_id"] for f in today if f.get("market")}),
                quote_times=sum(bool(p.get("observed_utc")) for p in settled),
                settled=len(settled), shadow_top_positive_blend=dict(
                    n=len(stricter), roi=sum(p["profit"] for p in stricter)/len(stricter) if stricter else None))


def winner_coverage(ledger, nations):
    """Score the first pre-match model only, including games without a price.

    No hindsight replacement by a later forecast. Restrict to league games.
    Never publish or attach later odds to an earlier prediction.
    """
    from datetime import datetime
    first = {}
    for f in ledger["forecasts"]:
        if f["league"] == nations:
            continue
        issued = datetime.fromisoformat(f["issued_utc"])
        start = datetime.fromisoformat(f["start_utc"])
        if not issued.tzinfo or not start.tzinfo or issued >= start:
            continue
        key = f["event_id"]
        if key not in first or issued < first[key][0]:
            first[key] = issued, f
    available = {f["day"] for _, f in first.values()}
    current = {p["day"] for p in ledger["picks"] if p["section"] == "TOP"}
    def score(floor, fill_once=False):
        selected = []
        # Evaluate whole simultaneous batches. A later high-rated match cannot
        # cancel the one earlier addition. No results or prices enter selection.
        batches = defaultdict(list)
        for issued, f in first.values():
            batches[f["day"], issued].append(f)
        covered = set()
        for (day, _), batch in sorted(batches.items()):
            candidates = []
            for f in batch:
                side = max(f["model"], key=f["model"].get)
                if side != "draw":
                    candidates.append((f, side))
            picks = [(f,s) for f,s in candidates if f["model"][s] >= floor]
            if fill_once and not picks and day not in covered and candidates:
                best = min(candidates, key=lambda x: (-x[0]["model"][x[1]], x[0]["event_id"]))
                if best[0]["model"][best[1]] >= .60:
                    picks = [best]
            if picks:
                covered.add(day)
                selected.extend(picks)
        active = {f["day"] for f, _ in selected}
        done = [(f, side) for f, side in selected if f.get("result") in ("home", "away", "draw")]
        wins = [f for f, side in done if f["result"] == side]
        return dict(issued=len(selected), observed_days=len(available), active_days=len(active),
                    additional_days=len(active-current), winning_days=len({f["day"] for f in wins}),
                    unpriced=sum(not f.get("market") for f, _ in selected),
                    settled=len(done), wins=len(wins), hit=len(wins)/len(done) if done else None)
    return {"p60": score(.60), "p70": score(.70), "p80": score(.80),
            "p70_first_gap": score(.70, fill_once=True)}
