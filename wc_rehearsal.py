"""Offline-only replay from immutable pre-issue state and a later results export.

python wc_rehearsal.py STATE AS_OF [--boards FILE] [--final STATE --until TIME]
Set HBT_RUNTIME_CONFIG to the pinned private input outside this checkout.
Boards are the archived native endpoints mapped to event lists with read_utc.
A flattened quote alone cannot demonstrate both original team spellings.
No collection, publication or ledger access. Run in a separate local process.
"""
import argparse
import json
from pathlib import Path
from unittest.mock import patch

import hbt
import hbt_feed as feed
import hbt_nations as nations
import hbt_offer as offer
import hbt_pulse as pulse
import hbt_sk as sk
from hbt_runtime import private_path, require_private_config


def replay(fixtures, history, aliases, boards, as_of, finals=(), until=None):
    rows, teams = nations.history()
    history, fixtures = nations.join(history, fixtures)
    fixtures = [f for f in fixtures if f["league"] == nations.LEAGUE]
    ids = {f[key] for f in fixtures for key in ("home_team_id", "away_team_id")}
    known = {k for k in ids if k in teams and aliases.get(k)}
    exact = {}
    for key in known:
        teams[key]["aliases"] = aliases[key]
        for spelling in aliases[key]:
            exact.setdefault(spelling, set()).add(key)
    counts = dict(fixtures=len(fixtures), teams=len(ids), missing_aliases=len(ids - known),
                  priced=0, picks=0, settled=0)
    if not boards:
        return counts
    by_id = {f["event_id"]: f for f in fixtures}
    if len(by_id) != len(fixtures):
        raise ValueError("ambiguous schedule")
    quotes = []
    # Simulate the issuance branch in this offline process only. No imports of
    # daily publishing or state transport. Restore process flags on every exit.
    with patch.dict("os.environ", {sk.FLAG: "on", "HBT_WC_ISSUE": "on"}):
        for endpoint, events in boards.items():
            if endpoint not in sk.BOOKS:
                continue
            events = [e for e in events if e.get("read_utc") and hbt.utc(e["read_utc"]) <= as_of]
            parsed, _ = pulse.parse(endpoint, events, fixtures, teams, as_of)
            # Check the whole board first so rejected duplicates cannot
            # disappear when filtering to exact, documented aliases.
            for e in events:
                a, b = exact.get(e.get("home"), set()), exact.get(e.get("away"), set())
                if len(a) != 1 or len(b) != 1 or a == b:
                    continue
                single, _ = pulse.parse(endpoint, [e], fixtures, teams, as_of)
                for q in single:
                    f = by_id[q["event_id"]]
                    if (q in parsed and sk.verified(q) and "1x2" in q
                            and {f["home_team_id"], f["away_team_id"]} == a | b):
                        quotes.append(q)
        fixtures, quotes = nations.retime(fixtures, quotes)
        counts["priced"] = sum(bool(offer.books(hbt.event(f), quotes, as_of))
                               for f in fixtures)
        if not counts["priced"]:
            return counts
        staged, _ = offer.offer(rows + history, fixtures, quotes, as_of)
        counts["picks"] = len(staged["picks"])
        if until:
            if until <= as_of or len({r["event_id"] for r in finals}) != len(finals):
                raise ValueError("ambiguous results or invalid time")
            graded, _ = offer.settle(finals, staged, until, verified_only=True)
            counts["settled"] = sum(p.get("result") in ("win", "loss") for p in graded["picks"])
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("as_of", type=hbt.utc)
    parser.add_argument("--boards", type=Path)
    parser.add_argument("--final", type=Path)
    parser.add_argument("--until", type=hbt.utc)
    a = parser.parse_args()
    require_private_config()
    if bool(a.final) != bool(a.until):
        parser.error("supply both final state and settlement time")
    history, fixtures, _, _ = feed.load(a.state / "feed", a.as_of)
    finals = []
    if a.final:
        feed.load(a.final / "feed", a.until, finals)
    aliases = json.loads(private_path("names.json").read_bytes())["teams"]
    boards = json.loads(a.boards.read_bytes()) if a.boards else {}
    print(json.dumps(replay(fixtures, history, aliases, boards, a.as_of, finals, a.until)))


if __name__ == "__main__":
    main()
