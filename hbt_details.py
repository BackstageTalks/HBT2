"""Match statistics (shots, saves, turnovers, fast breaks, suspensions) for a later test of the model.

python -m hbt_details claim   --state state      write the file of the day before any request, the workflow stores it
python -m hbt_details collect --state state      at most 50 requests, the hard daily limit of the free plan of HandballAPI (RapidAPI)

Only the private file research/rapid-details-v1/<day>.json is written. Nothing here reaches the model, the offer or the web.
First the finished matches of the last two days in the countries of our leagues, then older seasons of the leagues seen so far.
A day that was claimed is never read twice. The provider's ids and names stay as they are; an empty answer is not a zero.
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import hbt_feed

HOST = "handballapi.p.rapidapi.com"
LIMIT = 50
POOL = 350          # matches that wait for their statistics
EMPTY = 3           # a league without statistics is left after so many empty answers in one run
FOLDER = Path("research/rapid-details-v1")
COUNTRIES = {country for country, _, _ in hbt_feed.LEAGUES} | {"Czechia", "France", "Spain", "Sweden"}


class Stop(Exception):
    """No further request today."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, key, opener=None, pause=time.sleep):
        self.key, self.pause, self.left, self.used, self.status = key, pause, LIMIT, 0, Counter()
        self.http = opener or build_opener(NoRedirect())

    def get(self, path):
        for attempt in range(2):
            if self.left <= 0:
                raise Stop("budget")
            self.left, self.used = self.left - 1, self.used + 1
            self.pause(1 + attempt * 4)
            request = Request(f"https://{HOST}/api/handball/{path}", headers={"x-rapidapi-key": self.key, "x-rapidapi-host": HOST, "Accept": "application/json"})
            try:
                try:
                    answer = self.http.open(request, timeout=30)
                except HTTPError as error:
                    answer = error
                with answer:
                    code = answer.code
                    self.status[str(code)] += 1
                    for name in ("x-ratelimit-requests-remaining", "x-ratelimit-requests-per-day-remaining"):
                        value = answer.headers.get(name)
                        if value and value.isdecimal():
                            self.left = min(self.left, int(value))
                    if code in (204, 404):
                        return {}
                    if code == 200:
                        data = json.loads(answer.read(12_000_000))
                        if isinstance(data, dict):
                            return data
                        self.status["invalid"] += 1
                    elif code < 500:
                        raise Stop(f"http-{code}")
            except (OSError, ValueError):
                self.status["invalid"] += 1
        raise Stop("provider-error")


def statistics(data):
    """{name: [home, away, home of, away of]} of the whole match."""
    found = {}
    for period in data.get("statistics") or []:
        if period.get("period") == "ALL":
            for group in period.get("groups") or []:
                for item in group.get("statisticsItems") or []:
                    values = [item.get(k) for k in ("homeValue", "awayValue", "homeTotal", "awayTotal")]
                    if all(type(v) in (int, float) for v in values[:2]):
                        found[item["name"]] = values
    return found


def match(e, now):
    """A finished match with its score after 60 minutes, or None."""
    try:
        start, league = e["startTimestamp"], e["tournament"]["uniqueTournament"]
        score = [e[s].get("normaltime", e[s].get("current")) for s in ("homeScore", "awayScore")]
        if e["status"]["type"] != "finished" or start > now - 3 * 3600 or not all(type(v) is int and v > 0 for v in score):
            return None
        country = (e["tournament"].get("category") or league.get("category") or {}).get("name")
        return dict(id=int(e["id"]), t=start, league=int(league["id"]), name=league["name"], country=country, score=score,
                    teams=[int(e[s]["id"]) for s in ("homeTeam", "awayTeam")], names=[e[s]["name"] for s in ("homeTeam", "awayTeam")])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def collect(client, day, now, book, seen, save):
    pool, leagues = book["pool"], book["leagues"]

    def add(data):
        events = data.get("events") or []
        for e in events:
            m = match(e, now)
            if m and m["country"] in COUNTRIES and str(m["id"]) not in seen:
                pool[str(m["id"])] = m
                leagues.setdefault(str(m["league"]), {"name": m["name"], "seasons": [], "season": 0, "page": 0, "done": False})
        return len(events)

    def older():
        """One more page of old matches; the leagues take turns. False when nothing is left."""
        waiting = [k for k in sorted(leagues, key=int) if not leagues[k]["done"]]
        if not waiting:
            return False
        turn = book["turn"] = book.get("turn", 0) + 1
        key = waiting[turn % len(waiting)]
        league = leagues[key]
        if not league["seasons"]:
            league["seasons"] = [int(s["id"]) for s in client.get(f"unique-tournament/{key}/seasons").get("seasons") or []]
            league["done"] = not league["seasons"]
            return True
        found = add(client.get(f"unique-tournament/{key}/season/{league['seasons'][league['season']]}/matches/last/{league['page']}"))
        league["page"] += 1
        if not found:
            league["season"], league["page"] = league["season"] + 1, 0
            league["done"] = league["season"] >= len(league["seasons"])
        return True

    for back in (1, 2):
        add(client.get("matches/" + (day - timedelta(days=back)).strftime("%d/%m/%Y")))
    save()
    empty = Counter()
    while True:
        ready = [m for m in pool.values() if empty[m["league"]] < EMPTY]
        if not ready:
            if not older():
                return
            continue
        m = max(ready, key=lambda r: (r["t"], r["id"]))
        found = statistics(client.get(f"match/{m['id']}/statistics"))
        del pool[str(m["id"])]
        seen.add(str(m["id"]))
        if found:
            book["rows"].append(dict(m, stats=found, observed=datetime.now(timezone.utc).isoformat()))
        else:
            empty[m["league"]] += 1
            book["empty"].append(str(m["id"]))
        if client.used % 5 == 0:
            save()


def files(folder):
    return sorted(folder.glob("20??-??-??.json"))


def write(path, book):
    hbt_feed.write(path, json.dumps(book, ensure_ascii=False, sort_keys=True) + "\n")


def claim(folder, day):
    """True when the day is ours. The newest file carries the waiting matches and the place in the old seasons."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}.json"
    if path.exists():
        return False
    last = json.loads(files(folder)[-1].read_text(encoding="utf-8")) if files(folder) else {}
    write(path, {"result": "reserved", "pool": last.get("pool", {}), "leagues": last.get("leagues", {}), "turn": last.get("turn", 0), "rows": [], "empty": [], "calls": 0})
    return True


def run(folder, day, client, now):
    path = folder / f"{day}.json"
    book = json.loads(path.read_text(encoding="utf-8"))
    if book["result"] != "reserved":
        raise ValueError("the day was already read")
    seen = set()
    for file in files(folder):
        old = json.loads(file.read_text(encoding="utf-8"))
        seen |= {*old["empty"], *(str(r["id"]) for r in old["rows"])}

    def save():
        book["pool"] = {str(m["id"]): m for m in sorted(book["pool"].values(), key=lambda m: -m["t"])[:POOL]}
        book.update(calls=client.used, http=dict(client.status), left=client.left)
        write(path, book)

    problem = "interrupted"
    try:
        collect(client, day, now, book, seen, lambda: write(path, dict(book, calls=client.used)))
        problem = None
    except Stop as stop:
        problem = None if str(stop) == "budget" else str(stop)
    finally:
        book["result"] = problem or "ok"
        save()
    return problem


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("claim", "collect"))
    parser.add_argument("--state", type=Path, required=True)
    a = parser.parse_args()
    now = datetime.now(timezone.utc)
    folder = a.state / FOLDER
    if a.command == "claim":
        day = now.date()
        if claim(folder, day) and os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                out.write("claimed=true\n")
        return 0
    key = os.environ.pop("HB_DETAIL_KEY", "").strip()
    if not key:
        raise SystemExit("HB_DETAIL_KEY missing, no request sent")
    day = datetime.strptime(files(folder)[-1].stem, "%Y-%m-%d").date()      # the claimed day, also just after midnight
    return 2 if run(folder, day, Client(key), int(now.timestamp())) else 0


if __name__ == "__main__":
    sys.exit(main())
