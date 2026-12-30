"""The board for BlinQ #handball: names, picks and results. No model data; of the prices only the issued one with its bookmaker.

python -m hbt_display --state state            prints the board
python -m hbt_display --state state --publish  sends it with the GitHub identity of display.yml on main
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time
from urllib.request import Request, build_opener

import hbt
from hbt_offer import LOCAL, SECTIONS
from hbt_pulse import NoRedirect

URL = "https://agreeable-sky-011a7fe10.7.azurestaticapps.net/api/v1/handball-board"
AUDIENCE = "blinq-hbt-board-v1"
CARDS = {"TOP": "daily", "GOALS": "goals"}      # TOP and U/O
# Ledger names to the names of the web (tt_board.BOOKS); an unknown one stays off the page.
BOOKS = {"Niké": "Niké SK", "Niké SK": "Niké SK", "Fortuna": "Fortuna SK", "Fortuna SK": "Fortuna SK", "Tipsport": "Tipsport"}
SIDE = {"home": 0, "away": 1, "over": 0, "under": 1}


def betting_day(when):
    """The web counts days from 06:00 to 06:00 in Bratislava."""
    local = when.astimezone(LOCAL)
    return local.date() - timedelta(days=local.hour < 6)


def board(ledger, teams, now):
    today, cards = betting_day(now), {}
    for section in SECTIONS:
        days = {}
        for p in ledger["picks"]:
            day = betting_day(hbt.utc(p["start_utc"]))
            if p["section"] == section and 0 <= (today - day).days < 366:
                days.setdefault(str(day), []).append(p)
        for day, picks in days.items():
            # Issued rows keep their place: a later run only adds below.
            picks.sort(key=lambda p: (hbt.utc(p["issued_utc"]), -p["rank"], p["event_id"]))
            first = picks[0]["issued_utc"]
            days[day] = [row(p, n, first, teams) for n, p in enumerate(picks[:100], 1)]
        cards[CARDS[section]] = days
    return {"day": str(today), "generated": now.isoformat(), "cards": cards}


def row(p, rank, first, teams):
    out = {"start": p["start_utc"], "league": p["league"], "players": [teams[p[k]]["name"] for k in ("home_team_id", "away_team_id")],
           "side": SIDE[p["side"]], "probability": round(p["probability"], 4), "price": p["odds"], "rank": rank,
           "observed": p["issued_utc"], "score": p.get("score") if p.get("result") in ("win", "loss") else None}
    if p["section"] == "GOALS":
        out["line"] = p["line"]
    if BOOKS.get(p.get("bookmaker")):
        out["book"] = BOOKS[p["bookmaker"]]
    if p["issued_utc"] != first:
        out["added"] = True
    if p.get("result") == "void":
        out["excluded"] = True
    return out


def publish(data):
    urlopen = build_opener(NoRedirect()).open       # the identity must not travel to another host
    request = Request(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=" + AUDIENCE,
                      headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with urlopen(request, timeout=10) as answer:
        token = json.load(answer)["value"]
    request = Request(URL, json.dumps(data).encode(), {"Content-Type": "application/json", "X-HBT-Identity": token})
    with urlopen(request, timeout=60) as answer:
        if json.load(answer) != data:
            raise ValueError("handball readback mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--teams", type=Path, help="default: teams.json of the state")
    parser.add_argument("--publish", action="store_true")
    a = parser.parse_args()
    ledger = json.loads((a.state / "ledger.json").read_text(encoding="utf-8"))
    data = board(ledger, json.loads((a.teams or a.state / "teams.json").read_text(encoding="utf-8")), datetime.now(timezone.utc))
    if not a.publish:
        print(json.dumps(data, indent=1, ensure_ascii=False))
        return
    for attempt in range(3):
        try:
            publish(data)
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(8)
    print("Verified", data["day"], {card: len(days.get(data["day"], [])) for card, days in data["cards"].items()})


if __name__ == "__main__":
    main()
