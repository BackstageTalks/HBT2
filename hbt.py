"""Offline research for regulation-time handball. No network or publication code."""

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path


VERSION = "hbt-baseline-v1"
FIELDS = (
    "event_id", "league", "start_utc", "home_team_id", "away_team_id",
    "home_goals", "away_goals",
)
FIXTURES = Path(__file__).parent / "fixtures"


def utc(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0):
        raise ValueError("use an explicit UTC timestamp (Z or +00:00)")
    return dt


def tag(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("missing or noncanonical identifier")
    return value


def event(row):
    e = {field: tag(row[field]) for field in FIELDS[:5]}
    e["start_utc"] = utc(e["start_utc"])
    if e["home_team_id"] == e["away_team_id"]:
        raise ValueError("the home and away teams must differ")
    return e


def scores(path):
    events, identities = [], set()
    with Path(path).open(encoding="utf-8-sig", newline="") as src:
        reader = csv.DictReader(src)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("unexpected score CSV schema; see README")
        for row in reader:
            e = event(row)
            match_key = (e["league"], e["start_utc"], e["home_team_id"], e["away_team_id"])
            if e["event_id"] in identities or match_key in identities:
                raise ValueError(f"duplicate event: {e['event_id']}")
            identities.update((e["event_id"], match_key))
            for field in FIELDS[-2:]:
                v = row[field]
                if not isinstance(v, str) or not (v.isascii() and v.isdigit() and len(v) <= 3):
                    raise ValueError(f"invalid regulation-time goal count: {field}")
                e[field] = int(v)
            events.append(e)
    if not events:
        raise ValueError("empty score history")
    return sorted(events, key=lambda e: (e["start_utc"], e["event_id"]))


class Baseline:
    """League-specific Elo and shrunk attack/defence rates, fitted sequentially."""

    def __init__(self):
        self.club = defaultdict(lambda: [0, 0, 0, 1500.0])  # n, scored, conceded, Elo
        self.league = defaultdict(lambda: [0, 0, 0])         # n, home, away

    def predict(self, e):
        league = e["league"]
        nh, gf_h, ga_h, elo_h = self.club.get((league, e["home_team_id"]), (0, 0, 0, 1500))
        na, gf_a, ga_a, elo_a = self.club.get((league, e["away_team_id"]), (0, 0, 0, 1500))
        n, gh, ga = self.league.get(league, (0, 0, 0))
        hm, am = (gh + 10 * 30) / (n + 10), (ga + 10 * 28) / (n + 10)
        midpoint = (hm + am) / 2

        def rate(total, games):
            return (total + 10 * midpoint) / ((games + 10) * midpoint)

        margin = max(-0.15, min(0.15, (elo_h - elo_a) / 3000))
        lh = min(60, max(10, hm * rate(gf_h, nh) * rate(ga_a, na) * math.exp(margin)))
        la = min(60, max(10, am * rate(gf_a, na) * rate(ga_h, nh) * math.exp(-margin)))
        return lh, la, min(nh, na)

    def update_day(self, rows):
        deltas = defaultdict(float)
        for e in rows:
            league, hg, ag = e["league"], e["home_goals"], e["away_goals"]
            hkey, akey = (league, e["home_team_id"]), (league, e["away_team_id"])
            h, a = self.club[hkey], self.club[akey]
            p = 1 / (1 + 10 ** (-(h[3] - a[3] + 45) / 400))
            y = 1 if hg > ag else 0 if hg < ag else 0.5
            deltas[hkey] += 20 * (y - p)
            deltas[akey] -= 20 * (y - p)
            for record, x, z in ((h, hg, ag), (a, ag, hg)):
                record[0] += 1
                record[1] += x
                record[2] += z
            summary = self.league[league]
            summary[0] += 1
            summary[1] += hg
            summary[2] += ag
        for key, delta in deltas.items():
            self.club[key][3] += delta


def batches(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["start_utc"].date()].append(row)
    for dt in sorted(groups):
        yield dt, groups[dt]


def poisson(rate, length):
    p = [math.exp(-rate)]
    for k in range(1, length):
        p.append(p[-1] * rate / k)
    return p


def outcomes(home, away):
    # Finite truncation is far above the maximum permitted intensity.
    ph, pa = poisson(home, 240), poisson(away, 240)
    h = d = a = previous_away = 0.0
    away_total = math.fsum(pa)
    for x, y in zip(ph, pa):
        h += x * previous_away
        d += x * y
        a += x * max(0.0, away_total - previous_away - y)
        previous_away += y
    z = h + d + a
    return {"home": h / z, "draw": d / z, "away": a / z}


def totals(home, away, line):
    p = poisson(home + away, 400)
    under = math.fsum(p[:math.ceil(line)])
    push = p[int(line)] if line.is_integer() else 0.0
    return {"under": under, "over": max(0.0, 1 - under - push), "push": push}


def evaluate(rows, test_from):
    model = Baseline()
    n = hits = draws = 0
    loss = brier = absolute_error = 0.0
    for day, group in batches(rows):
        if day >= test_from:
            for e in group:
                lh, la, seen = model.predict(e)
                if seen < 3:
                    continue
                hg, ag = e["home_goals"], e["away_goals"]
                result = "home" if hg > ag else "away" if hg < ag else "draw"
                probs = outcomes(lh, la)
                n += 1
                draws += result == "draw"
                hits += max(probs, key=probs.get) == result
                loss -= math.log(max(1e-12, probs[result]))
                brier += sum((p - (k == result)) ** 2 for k, p in probs.items())
                absolute_error += abs(hg + ag - lh - la)
        model.update_day(group)
    return {"offline_only": True, "published": False, "model_version": VERSION,
            "test_from": str(test_from), "eligible_matches": n, "test_draws": draws,
            "accuracy_1x2": hits / n if n else None, "log_loss_1x2": loss / n if n else None,
            "brier_1x2": brier / n if n else None,
            "goals_mae": absolute_error / n if n else None, "yield": None}


def positive_decimal(x):
    return (isinstance(x, (int, float)) and not isinstance(x, bool)
            and 1 < x < math.inf)


def validated_quotes(e, snapshot, as_of):
    """Validate markets independently; only complete, fresh, same-source quotes pass."""
    if not isinstance(snapshot, dict):
        return {}, "invalid_snapshot"
    try:
        if (snapshot["event_id"] != e["event_id"]
                or utc(snapshot["start_utc"]) != e["start_utc"]
                or snapshot["settlement"] != "regular_time"):
            return {}, "identity_or_scope_mismatch"
        tag(snapshot["bookmaker"])
        observed = utc(snapshot["observed_utc"])
        if not observed <= as_of < e["start_utc"] or as_of - observed > timedelta(hours=2):
            return {}, "stale_or_not_prematch"
    except (KeyError, ValueError, TypeError):
        return {}, "invalid_snapshot"
    out = {}
    triplet = snapshot.get("1x2", {})
    if isinstance(triplet, dict) and set(triplet) == {"home", "draw", "away"} and all(
            positive_decimal(p) for p in triplet.values()):
        out["1x2"] = triplet.copy()
    ou = snapshot.get("total", {})
    if isinstance(ou, dict) and set(ou) == {"line", "over", "under"}:
        line = ou["line"]
        if (isinstance(line, (int, float)) and not isinstance(line, bool)
                and 0 < line <= 200 and (float(line) * 2).is_integer()
                and positive_decimal(ou["over"]) and positive_decimal(ou["under"])):
            out["total"] = ou.copy()
    return out, "validated" if out else "invalid_or_missing_markets"


def dry_run(rows, e, snapshot, as_of, synthetic, input_hash=None):
    out = {"offline_only": True, "synthetic": synthetic, "published": False, "entries": [],
           "model_version": VERSION, "event_id": e["event_id"], "start_utc": e["start_utc"].isoformat(),
           "as_of_utc": as_of.isoformat(), "input_sha256": input_hash, "shadow": {}}
    if as_of >= e["start_utc"]:
        return dict(out, status="started_event")
    if any(row["event_id"] == e["event_id"] for row in rows):
        return dict(out, status="event_already_in_history")
    quotes, status = validated_quotes(e, snapshot, as_of)
    if not quotes:
        return dict(out, status=status)
    model = Baseline()
    for day, group in batches(rows):
        if day < as_of.date():
            model.update_day(group)
    lh, la, seen = model.predict(e)
    if seen < 3:
        return dict(out, status="insufficient_prior_matches")
    out.update(status="research_only", bookmaker=snapshot["bookmaker"],
               observed_utc=snapshot["observed_utc"])
    if "1x2" in quotes:
        out["shadow"]["1x2"] = {"probabilities": outcomes(lh, la), "quotes": quotes["1x2"]}
    if "total" in quotes:
        total = quotes["total"]
        out["shadow"]["total"] = {"expected_goals": lh + la, "quotes": total,
                                 "probabilities": totals(lh, la, float(total["line"]))}
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    evaluation = commands.add_parser("evaluate")
    evaluation.add_argument("--scores", type=Path, default=FIXTURES / "scores.csv")
    evaluation.add_argument("--test-from", type=date.fromisoformat, default=date(2025, 1, 5))
    dry = commands.add_parser("dry-run")
    dry.add_argument("--scores", type=Path)
    dry.add_argument("--event", type=Path)
    dry.add_argument("--quotes", type=Path)
    dry.add_argument("--as-of")
    args = parser.parse_args()
    try:
        if args.command == "evaluate":
            result = evaluate(scores(args.scores), args.test_from)
            result["synthetic"] = args.scores.resolve() == (FIXTURES / "scores.csv").resolve()
            result["input_sha256"] = hashlib.sha256(args.scores.read_bytes()).hexdigest()
        else:
            custom = (args.scores, args.event, args.quotes, args.as_of)
            if any(custom) and not all(custom):
                parser.error("provide all four custom inputs, or omit all for synthetic fixtures")
            names = (args.scores or FIXTURES / "scores.csv",
                     args.event or FIXTURES / "event.json",
                     args.quotes or FIXTURES / "quotes.json")
            result = dry_run(scores(names[0]), event(json.loads(names[1].read_text())),
                             json.loads(names[2].read_text()),
                             utc(args.as_of or "2025-01-08T17:00:00Z"),
                             any(p.resolve().is_relative_to(FIXTURES.resolve()) for p in names),
                             hashlib.sha256(names[0].read_bytes()).hexdigest())
        print(json.dumps(result, indent=2, allow_nan=False))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(2, f"invalid local input: {exc}\n")


if __name__ == "__main__":
    main()
