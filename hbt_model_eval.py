"""Walk-forward comparison of the Poisson baseline and HBT V1 on one league CSV.

python -m hbt_model_eval --scores local/de-hbl-2026-27.csv
Each day is predicted from earlier UTC days only. No prices, so no yield.
"""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random
from statistics import mean

import hbt
import hbt_model as v1
from hbt_runtime import require_private_config

LINES = (56.5, 58.5, 60.5, 62.5, 64.5)  # pseudo lines, not bookmaker lines


def replay(rows, config=v1.Config, min_games=3):
    if len({e["league"] for e in rows}) != 1:
        raise ValueError("evaluate one league at a time")
    base, past, out = hbt.Baseline(), [], []
    for day, group in hbt.batches(rows):
        if past:
            start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            model = v1.Model(config).fit(past, start)
            for e in group:
                lh, la, seen = base.predict(e)
                if seen < min_games:
                    continue
                p = model.predict(e["home_team_id"], e["away_team_id"])
                hg, ag = e["home_goals"], e["away_goals"]
                out.append({
                    "day": day, "goals": hg + ag,
                    "result": "home" if hg > ag else "away" if hg < ag else "draw",
                    "poisson": (hbt.outcomes(lh, la), lh + la,
                                [hbt.totals(lh, la, x)["over"] for x in LINES]),
                    "v1": (v1.outcomes(p), p["total"], [v1.totals(p, x)["over"] for x in LINES])})
        base.update_day(group)
        past += group
    return out


def loss(r, name):
    return -math.log(max(1e-12, r[name][0][r["result"]]))


def summary(rows, name):
    picks = [(max(r[name][0].values()), max(r[name][0], key=r[name][0].get) == r["result"]) for r in rows]
    sure = [hit for p, hit in picks if p >= 0.70]
    ou = [-math.log(max(1e-12, p if r["goals"] > x else 1 - p))
          for r in rows for x, p in zip(LINES, r[name][2])]
    return {"matches": len(rows), "accuracy": mean(h for _, h in picks),
            "log_loss_1x2": mean(loss(r, name) for r in rows),
            "goals_mae": mean(abs(r["goals"] - r[name][1]) for r in rows),
            "log_loss_goals": mean(ou),
            "from_70_percent": {"matches": len(sure), "hits": sum(sure)}}


def difference(rows, draws=4000):
    """V1 minus Poisson log loss; 95 % interval resampled by calendar week."""
    weeks = {}
    for r in rows:
        weeks.setdefault(r["day"].isocalendar()[:2], []).append(loss(r, "v1") - loss(r, "poisson"))
    groups, rng = list(weeks.values()), random.Random(1)
    s = sorted(mean(v for _ in groups for v in rng.choice(groups)) for _ in range(draws))
    return {"delta": mean(v for g in groups for v in g), "weeks": len(groups),
            "low": s[int(draws * .025)], "high": s[int(draws * .975)]}


def report(rows):
    out = replay(rows)
    if not out:
        raise ValueError("no eligible matches")
    return {"offline_only": True, "yield": None, "model_version": v1.VERSION,
            "poisson": summary(out, "poisson"), "v1": summary(out, "v1"),
            "log_loss_1x2_v1_minus_poisson": difference(out)}


if __name__ == "__main__":
    require_private_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scores", type=Path, required=True)
    print(json.dumps(report(hbt.scores(parser.parse_args().scores)), indent=2))
