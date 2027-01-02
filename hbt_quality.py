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
        def loss(key):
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
                nations_paired=sum(f["league"] == nations for f in first.values()),
                priced_today=len({f["event_id"] for f in today if f.get("market")}),
                quote_times=sum(bool(p.get("observed_utc")) for p in settled),
                settled=len(settled), shadow_top_positive_blend=dict(
                    n=len(stricter), roi=sum(p["profit"] for p in stricter)/len(stricter) if stricter else None))
