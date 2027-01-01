"""Offline-only SportsAPI.app trial rehearsal. No transport or credential access.

Supply saved replies by relative path as (HTTP status, decoded body, remaining
after request). Key quota comes from the body. The caller must supply only
approved HDB crosswalks keyed by (league ID, home ID, away ID, UTC kickoff),
with source numeric IDs and HDB fields final, half (pairs or None). No joins
by names. Missing HDB rows are excluded. Results are private aggregate counts,
never evidence for a production import.
"""
from collections import Counter
from datetime import datetime, timezone

DAYS = ("2026-12-27", "2026-12-29")
FIELDS = {
    "attempts": {"totalShots", "shotAttempts", "shotsTotal"},
    "saves": {"saves", "goalkeeperSaves"},
    "seven_metre": {"sevenMeterGoals", "sevenMeterThrows", "sevenMeterShots"},
    "turnovers": {"turnovers"},
}
SIDES = ("home", "away")


def natural(n):
    return type(n) is int and n >= 0


def score(row, key):
    values = tuple(row.get(side + "Score", {}).get(key) for side in SIDES)
    return values if all(map(natural, values)) else None


def identity(row, day):
    ids = tuple(row[k]["id"] for k in ("league", *SIDES))
    start = datetime.fromisoformat(row["startTime"].replace("Z", "+00:00"))
    if start.tzinfo is None or not all(natural(i) and i for i in ids) or ids[1] == ids[2]:
        raise ValueError
    utc = start.astimezone(timezone.utc)
    if utc.date().isoformat() != day:
        raise ValueError
    return (*ids, utc.isoformat())


def metrics(stats, lineups):
    found = set()
    for period in stats.get("periods", []):
        if period.get("period") != "all":
            continue
        for group in period["groups"]:
            for item in group["items"]:
                if all(natural((item.get(side) or {}).get("value")) for side in SIDES):
                    found.update(k for k, keys in FIELDS.items() if item.get("key") in keys)
    players = [(lineups.get(side) or {}).get("players") or [] for side in SIDES]
    if all(any((p.get("player") or {}).get("id") for p in team) for team in players):
        found.add("lineups")
        if all(any(natural(v) for p in team for v in (p.get("statistics") or {}).values())
               for team in players):
            found.add("player_stats")
    return found


def replay(replies, crosswalk, *, enabled=False):
    report = dict(status="disabled", simulated_requests=0, http=[], remaining=None,
                  partial_days=0, leagues=0, counts=Counter())
    if enabled is not True:
        return report
    report["status"] = "hold"
    counts = report["counts"]

    def read(path):
        previous = report["remaining"]
        if report["simulated_requests"] >= 7 or previous == 0:
            raise ValueError
        report["simulated_requests"] += 1
        status, body, remaining = replies["/v2/" + path]
        if type(status) is not int or not 100 <= status <= 599:
            raise ValueError
        report["http"].append(status)
        if status != 200:
            raise ValueError
        if path == "key":
            key = body["data"]
            if key["type"] != "secret" or key["plan"] not in ("free", "trial"):
                raise ValueError
            quota = key["quota"]
            remaining = quota["remaining"]
            if not all(natural(quota[k]) for k in ("limit", "used", "remaining")):
                raise ValueError
            if remaining < 6 or quota["used"] + remaining != quota["limit"]:
                raise ValueError
        elif not natural(remaining) or remaining != previous - 1:
            raise ValueError
        report["remaining"] = remaining
        return body

    try:
        read("key")
        candidates = []
        for day in DAYS:
            page = read(f"fixtures?date={day}&sport=handball")
            meta = page["meta"]
            if meta["date"] != day or meta["sport"] != "handball" or meta["page"] != 0:
                raise ValueError
            if meta.get("hasNextPage") is not False or meta.get("nextCursor") or meta.get("complete") is not True:
                report["partial_days"] += 1
            for row in page["data"]:
                if row["sport"] != "handball" or row["status"]["type"] != "finished":
                    continue
                key = identity(row, day)
                if key in crosswalk and natural(row["id"]) and row["id"]:
                    candidates.append((row["id"], key, row))
        ids = Counter(r[0] for r in candidates)
        keys = Counter(r[1] for r in candidates)
        selected, leagues = [], set()
        for fixture, key, row in candidates:
            if ids[fixture] != 1 or keys[key] != 1:
                counts["ambiguous"] += 1
                continue
            final, half = score(row, "current"), score(row, "period1")
            old = crosswalk[key]
            if not final or (half and any(a > b for a, b in zip(half, final))):
                counts["invalid"] += 1
                continue
            if any(value and old[name] is not None and tuple(old[name]) != value
                   for name, value in (("final", final), ("half", half))):
                counts["conflict"] += 1
                continue
            for name, value in (("final", final), ("half", half)):
                if value:
                    counts[name + ("_candidate" if old[name] is None else "_confirmed")] += 1
            leagues.add(key[0])
            selected.append(fixture)
        report["leagues"] = len(leagues)
        for fixture in selected[:2]:
            root = f"fixtures/{fixture}/"
            stats = read(root + "statistics")["data"]
            lineups = read(root + "lineups")["data"]
            counts.update(metrics(stats, lineups))
            counts["details"] += 1
        report["status"] = "replayed" if selected else "no_match"
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        pass
    return report
