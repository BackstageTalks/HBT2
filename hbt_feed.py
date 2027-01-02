"""Results and fixtures of many leagues from Handball Highlights API (RapidAPI, free plan, 100 requests a day).

python -m hbt_feed --folder state/feed [--calls 60]

hbt_daily.py runs it. First the matches of yesterday and today in every league, then the missing or old seasons until the
budget of the run is used; the next run continues. Each file <league>-<season>.csv keeps the provider's ids, names, status
and goals by halves. load() turns the files into the results, fixtures and teams of hbt_daily.py. The key is never printed.
"""
import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import time
import warnings

from hbt_period_enrichment import enriched, load_manifest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

HOST = "handball-highlights-api.p.rapidapi.com"
RESERVE = 5         # requests left for a person
DAY_RESERVE = 30    # requests the history leaves for today's matches in the later runs of the day
MIN_HISTORY = 120   # finished matches a league needs before the model may price it
OFFICIAL = {"de-hbl", "dk-herreligaen"}     # these come from the official pages; here they only check the source
PAGE = 100
FIELDS = ("id", "start_utc", "home_id", "home", "away_id", "away", "status", "score", "first", "second", "week")
# Leagues the Slovak bookmakers price most, in this order: (country, provider's name, our id).
LEAGUES = [
    ("Germany", "2. Bundesliga", "de-2hbl"), ("Norway", "Eliteserien", "no-eliteserien"), ("Poland", "Superliga", "pl-superliga"),
    ("Portugal", "Andebol 1", "pt-andebol1"), ("Switzerland", "NLA", "ch-nla"), ("Hungary", "NB I", "hu-nb1"),
    ("Czech Republic", "Extraliga", "cz-extraliga"), ("Slovakia", "Extraliga", "sk-extraliga"), ("Austria", "HLA", "at-hla"),
    ("Slovenia", "1. A DRL", "si-1drl"), ("Romania", "Liga Națională", "ro-liga"), ("Croatia", "Premijer liga", "hr-premijer"),
    ("France", "Proligue", "fr-proligue"), ("Sweden", "Allsvenskan", "se-allsvenskan"), ("Denmark", "1. Division", "dk-1division"),
    ("Spain", "División de Honor Plata", "es-plata"), ("Norway", "1. Division", "no-1division"),
    ("Germany", "Bundesliga Women", "de-women"), ("Germany", "2. Bundesliga Women", "de-2women"), ("France", "LFH Division 1 Women", "fr-women"),
    ("Denmark", "Kvindeligaen Women", "dk-women"), ("Norway", "Eliteserien Women", "no-women"), ("Sweden", "Handbollsligan Women", "se-women"),
    ("Hungary", "NB I Women", "hu-women"), ("Spain", "División de Honor Women", "es-women"), ("Poland", "Superliga Women", "pl-women"),
    ("Norway", "1. Division Women", "no-1women"), ("Russia", "Superleague", "ru-superleague"), ("Russia", "Super League Women", "ru-women"),
    ("Iceland", "Úrvalsdeild", "is-urvalsdeild"), ("Netherlands", "Eredivisie", "nl-eredivisie"), ("Ukraine", "Superleague", "ua-superleague"),
    ("World", "World Championship", "wc-men"),      # hbt_nations.py
    ("Germany", "Bundesliga", "de-hbl"), ("Denmark", "Herreligaen", "dk-herreligaen")]      # the last two check the source against HDB


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Stop(Exception):
    """The source does not answer as expected."""


class Budget(Exception):
    """Normal end: the free requests are used."""


def ask(path, key, opener=None, **query):
    request = Request(f"https://{HOST}{path}?{urlencode(query)}", headers={
        "x-rapidapi-key": key, "x-rapidapi-host": HOST, "Accept": "application/json", "User-Agent": "BlinQ-HBT/1.0"})
    try:
        with (opener or build_opener(NoRedirect())).open(request, timeout=60) as answer:
            left = answer.headers.get("x-ratelimit-requests-remaining")
            body = json.loads(answer.read())
    except HTTPError as error:
        if error.code == 429:
            raise Budget("the plan's limit is used, HTTP 429") from None
        raise Stop(f"HTTP {error.code} at {path}") from None
    except (OSError, ValueError) as error:
        raise Stop(f"{type(error).__name__} at {path}") from None
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise Stop(f"unexpected answer at {path}")
    return body, int(left) if left and left.isdecimal() else None


def row(m):
    s = (m.get("state") or {})
    score = s.get("score") or {}
    clean = lambda v: re.sub(r"\s", "", v) if isinstance(v, str) else ""
    return dict(zip(FIELDS, (m["id"], m["date"], m["homeTeam"]["id"], m["homeTeam"]["name"], m["awayTeam"]["id"], m["awayTeam"]["name"],
                             s.get("description") or "", clean(score.get("current")), clean(score.get("firstHalf")), clean(score.get("secondHalf")),
                             m.get("week") or "")))


def write(path, text):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def season_of(now):
    return now.year if now.month >= 7 else now.year - 1


def wc_calendar():
    return os.environ.get("HBT_WC_CALENDAR") == "on"


def _on_utc_day(m, day):
    """The unindexed WC exception accepts only aware starts on the requested UTC day."""
    try:
        start = datetime.fromisoformat(m["date"].replace("Z", "+00:00"))
        return start.tzinfo is not None and start.astimezone(timezone.utc).date() == day
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def read_with_duplicates(path):
    if not path.exists():
        return {}, set()
    rows, duplicates = {}, set()
    with path.open(encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            key = row["id"]
            if key in rows:
                duplicates.add(key)
            rows[key] = row
    return rows, duplicates


def read(path):
    return read_with_duplicates(path)[0]


def corrected(rows, league, fixes):
    """Apply proved corrections (corrections.json) while the provider still sends the wrong score. The files stay as received.
    Only matches decided in 60 minutes: after extra time the halves are needed.
    A corrected match keeps only its result: the halves of the wrong score are not used."""
    out = dict(rows)
    for key, fix in fixes.items():
        r = out.get(key)
        if r and r["status"] == "Finished" and fix["league"] == league and r["score"] == fix["was"] and r["start_utc"] == fix["start_utc"]:
            out[key] = dict(r, score=fix["score"], first="", second="")
    return out


def store(path, rows):
    out = io.StringIO()
    table = csv.DictWriter(out, FIELDS, lineterminator="\n")
    table.writeheader()
    table.writerows(sorted(rows.values(), key=lambda r: (r["start_utc"], int(r["id"]))))
    write(path, out.getvalue())


def run(folder, key, now, calls=60, back=1, opener=None, pause=time.sleep):
    folder.mkdir(parents=True, exist_ok=True)
    index = folder / "index.json"
    state = json.loads(index.read_text(encoding="utf-8")) if index.exists() else {"ids": {}, "seasons": {}}
    spent, left, report, problem, current, today = 0, None, [], None, season_of(now), False

    def pages(path, reserve=RESERVE, **query):
        """All rows of one list. The answer that reports the end of the daily limit is still used."""
        nonlocal spent, left
        rows, total, offset = [], None, 0
        while total is None or offset < total:
            if spent >= calls:
                raise Budget("budget of this run used")
            # The first response consumes one request. Missing/malformed quota
            # telemetry cannot authorize a second request, including the daily lists.
            if spent and left is None:
                raise Budget("quota header unavailable; no further requests")
            if left is not None and left <= reserve:
                raise Budget("daily limit of the plan is near")
            if spent:
                pause(1.2)
            spent += 1
            body, left = ask(path, key, opener, limit=PAGE, offset=offset, **query)
            total = (body.get("pagination") or {}).get("totalCount")
            if type(total) is not int:
                raise Stop(f"no totalCount at {path}")
            rows += body["data"]
            offset += PAGE
            if not body["data"] and len(rows) < total:
                raise Stop(f"an empty page before the end at {path}")
        return rows

    try:
        if len(state["ids"]) < len(LEAGUES):
            found = {((x.get("country") or {}).get("name"), x.get("name")): x["id"] for x in pages("/leagues")}
            state["ids"] = {ours: found[(c, n)] for c, n, ours in LEAGUES if (c, n) in found}
            report += [f"unknown league {c} / {n}" for c, n, _ in LEAGUES if (c, n) not in found]
        ours = {v: k for k, v in state["ids"].items()}
        for day in (now.date(), now.date() - timedelta(days=1)):
            changed = {}
            for m in pages("/matches", date=str(day)):
                league, year = ours.get(m["league"]["id"]), m["league"].get("season")
                # A January World Championship can use its calendar year while
                # clubs still use last July's season. A daily page is never a
                # complete season, so keep it out of the annual refresh index.
                wc_daily = (wc_calendar() and league == "wc-men" and day.year > current
                            and str(year) == str(day.year) and _on_utc_day(m, day))
                if league and (f"{league}-{year}" in state["seasons"] or wc_daily):
                    changed.setdefault(f"{league}-{year}", {})[str(m["id"])] = row(m)
            for name, rows in changed.items():
                store(folder / f"{name}.csv", read(folder / f"{name}.csv") | rows)
            report.append(f"{day}: {sum(map(len, changed.values()))} matches of our leagues")
        today = True
        for season in range(current, current - back - 1, -1):
            for _, _, league in LEAGUES:
                name, done = f"{league}-{season}", state["seasons"].get(f"{league}-{season}")
                if league not in state["ids"] or done and (season < current or (now - datetime.fromisoformat(done["read"])).days < 7):
                    continue
                rows = {str(m["id"]): row(m) for m in pages("/matches", DAY_RESERVE, leagueId=state["ids"][league], season=season)}
                store(folder / f"{name}.csv", rows)
                state["seasons"][name] = {"read": now.isoformat(), "matches": len(rows)}
                report.append(f"{name}: {len(rows)}")
    except Budget as stop:
        report.append(f"stopped: {stop}")
        if not today:       # the history may wait, the matches of the day may not
            problem = f"feed: the matches of the day were not read: {stop}"
    except Stop as stop:
        problem = f"feed: {stop}"
    write(index, json.dumps(state, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
    return {"requests": spent, "seasons": len(state["seasons"]), "problem": problem, "report": report}


def regulation(r):
    """Goals after 60 minutes, or None. After extra time or penalties only the two halves say it.
    In a match that has just ended the halves lag behind the score, so there the score counts."""
    pair = lambda text: tuple(map(int, text.split("-"))) if re.fullmatch(r"\d{1,2}-\d{1,2}", text) else None
    first, second, score = map(pair, (r["first"], r["second"], r["score"]))
    if not r["status"].startswith("Finished"):
        return None
    if r["status"] != "Finished":
        score = (first[0] + second[0], first[1] + second[1]) if first and second else None
    return score if score and sum(score) >= 30 else None      # conservative forfeit cutoff


# One official, independently corroborated regulation result below the generic
# 30-goal forfeit cutoff.  Keep the entire provider row, file, and fixture
# identity pinned: do not infer validity for any other low-scoring game.
# RFEBM official result: https://resultadosbalonmano.isquad.es/resultados_completos.php?id=1031130&seleccion=0
# Club's exact half/final evidence: https://cbmelche.es/nicole-morales-marca-la-diferencia-16-12/
_LOW_TOTAL_ROW = dict(zip(FIELDS, ("152100865", "2026-03-18T19:00:00.000Z",
    "848380", "BM Elche Women", "850082", "Guardés Women",
    "Finished", "16-12", "8-2", "8-10", "23")))
_LOW_TOTAL_FILE = "es-women-2025.csv"
_LOW_TOTAL_LEAGUE = "es-women"


def _verified_low_total(row):
    """Bypass only the exact independently verified 60-minute result."""
    if row == _LOW_TOTAL_ROW:
        return (16, 12)
    return None


def _wc_duplicate(copies, now):
    """Resolve one provider ID across seasons. Reject contradictory evidence."""
    if any(not all(isinstance(r.get(field), str) for field in FIELDS) for r in copies):
        return None
    if len({r["id"] for r in copies}) != 1 or not copies[0]["id"].strip():
        return None
    try:
        identity = {(datetime.fromisoformat(r["start_utc"].replace("Z", "+00:00")),
                     r["home_id"], r["away_id"]) for r in copies}
    except (AttributeError, TypeError, ValueError):
        return None
    if len(identity) != 1:
        return None
    start, home, away = identity.pop()
    if not start.tzinfo or not home.strip() or not away.strip() or home == away:
        return None
    terminal = {}
    for r in copies:
        status = r["status"] or ""
        if status in ("Finished", "Finished after extra time", "Finished after penalties"):
            goals = regulation(r)
            if not goals or start > now:
                return None
            terminal[goals] = r
        elif status in ("Cancelled", "Awarded", "Abandoned"):
            terminal["off"] = r
        elif status not in ("Not started", "In progress"):
            return None
    if terminal:
        return next(iter(terminal.values())) if len(terminal) == 1 else None
    return copies[0] if all(r["status"] == "Not started" for r in copies) else None


def load(folder, now, settlement=None):
    """Gate pricing and model history only. Settlement keeps each exact provider ID."""
    results, fixtures, teams, off = [], [], {}, set()
    every = {}
    path = folder / "corrections.json"
    fixes = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    period_enrichments = load_manifest(folder)
    championship = defaultdict(list)
    # Separate, default-off proof; any duplicate native ID in a loaded feed
    # (including a different season or country) withholds this exception.
    low_total_on = os.environ.get("HBT_VERIFIED_LOW_TOTAL") == "on"
    low_total_id = _LOW_TOTAL_ROW["id"]
    low_total_seen = 0
    low_total_same_match = 0
    low_total_raw = None
    for path in sorted(folder.glob("*-20??.csv")):
        league = path.stem[:-5]
        if league not in {x[2] for x in LEAGUES} - OFFICIAL:
            continue
        raw_rows, duplicates = read_with_duplicates(path)
        if low_total_on and league == _LOW_TOTAL_LEAGUE:
            # A second native ID for the same kickoff and unordered teams
            # is ambiguous even if the primary proof row itself is unique.
            for key, raw in raw_rows.items():
                if {raw["home_id"], raw["away_id"]} == {_LOW_TOTAL_ROW["home_id"], _LOW_TOTAL_ROW["away_id"]}:
                    if datetime.fromisoformat(raw["start_utc"].replace("Z", "+00:00")) == datetime.fromisoformat(_LOW_TOTAL_ROW["start_utc"].replace("Z", "+00:00")):
                        low_total_same_match += 2 if key in duplicates else 1
        if low_total_on and low_total_id in raw_rows:
            low_total_seen += 2 if low_total_id in duplicates else 1
            if (path.name == _LOW_TOTAL_FILE and league == _LOW_TOTAL_LEAGUE
                    and low_total_id not in fixes and low_total_id not in duplicates):
                low_total_raw = raw_rows[low_total_id]
        rows = enriched(corrected(raw_rows, league, fixes), path.name, period_enrichments, now,
                        set(fixes) | duplicates)
        if league == "wc-men" and wc_calendar():
            every.setdefault(league, {})
            for key, entry in rows.items():
                championship[key].append(entry)
        elif league in {x[2] for x in LEAGUES} - OFFICIAL:
            every.setdefault(league, {}).update(rows)
    if championship:
        for key, copies in championship.items():
            resolved = copies[0] if len(copies) == 1 else _wc_duplicate(copies, now)
            if resolved and key:
                every["wc-men"][key] = resolved
        conflicts = len(championship) - len(every["wc-men"])
        if conflicts:
            warnings.warn(f"World Championship season conflicts withheld: {conflicts}", RuntimeWarning)
    for league, rows in every.items():
        done = {k: regulation(r) for k, r in rows.items()}
        if (low_total_on and low_total_seen == 1 and low_total_same_match == 1
                and league == _LOW_TOTAL_LEAGUE
                and low_total_raw is not None and low_total_raw == rows.get(low_total_id)):
            # Never override a valid generic result or a provider correction.
            if done[low_total_id] is None:
                done[low_total_id] = _verified_low_total(low_total_raw)
        when = lambda r: datetime.fromisoformat(r["start_utc"].replace("Z", "+00:00"))
        eligible = len({(when(r), r["home_id"], r["away_id"]) for k, r in rows.items() if done[k] and when(r) <= now and r["home_id"] != r["away_id"]}) >= MIN_HISTORY or league == "wc-men"
        played = Counter()
        for k, r in sorted(rows.items(), key=lambda x: x[1]["start_utc"]):
            start = datetime.fromisoformat(r["start_utc"].replace("Z", "+00:00"))
            home, away = f"{league}:{r['home_id']}", f"{league}:{r['away_id']}"
            if home == away:
                continue
            e = dict(event_id=f"hh:{k}", league=league, start_utc=start, home_team_id=home, away_team_id=away)
            for team, name in ((home, r["home"]), (away, r["away"])):
                known = teams.setdefault(team, {"name": name.strip(), "aliases": []})
                known["name"] = re.sub(r" Women$", "", name.strip())     # the league already says it
                known["aliases"] = sorted({*known["aliases"], name.strip()})
            if done[k]:
                key = start, home, away
                played[key] += 1
                if start <= now:
                    result = dict(e, home_goals=done[k][0], away_goals=done[k][1])
                    if settlement is not None:
                        settlement.append(result)
                    if eligible and played[key] == 1:
                        results.append(result)
            elif r["status"] in ("Cancelled", "Awarded", "Abandoned"):
                off.add(e["event_id"])
            elif eligible and r["status"] == "Not started":
                fixtures.append(dict(e, start_utc=start.isoformat(), phase="regular" if r["week"] in ("",) or r["week"].isdigit() else "playoff"))
    return results, fixtures, teams, off


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--calls", type=int, default=60)
    a = parser.parse_args()
    key = os.environ.get("RAPIDAPI_KEY", "").strip()
    if not key:
        raise SystemExit("RAPIDAPI_KEY missing, no request sent")
    print(json.dumps(run(a.folder, key, datetime.now(timezone.utc), a.calls), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
