"""Daily HDB update from public league pages: new results and the fixture list. No odds, no credits.

python -m hdb_update --scores data/scores.csv --teams teams.json --fixtures output/fixtures.json [--dry-run]

A stored result is never rewritten: a different score is reported and the run ends with code 1.
Only the regular season counts: the first meeting of each home-away pair in a season.
Needs lxml for the four HTML sources. 
"""
import argparse
import base64
import csv
from datetime import datetime, timedelta, timezone
from html import unescape
import io
import json
import os
from pathlib import Path
import re
import time
import unicodedata
import zlib
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import hbt
from hbt_runtime import CONFIG, require_private_config

UTC = timezone.utc
AGENT = "BlinQ-HBT/1.0 (non-profit handball statistics; one run a day)"
FINAL = timedelta(days=14)    # until then the source may correct a result
PLAYED = timedelta(hours=1, minutes=45)     # a score sooner after the start may still be live
SWEDEN = {2026: ("28137", "1182222")}       # Profixio league and category; a new pair every season
HBL = "https://embed-api.eui.connect.sportradar.com/v1/embed/248/fixtures?locale=de-DE"
MONTHS = {m: i for i, m in enumerate("janv fevr mars avr mai juin juil aout sept oct nov dec".split(), 1)}
MONTHS.update(avril=4, juillet=7)
FORFEITS = ({0}, {0, 10}, {0, 20})


def season(when):
    return when.year if when.month >= 7 else when.year - 1


def get(url, data=None):
    request = Request(url, urlencode(data).encode() if data else None,
                      {"User-Agent": AGENT, **({"X-Requested-With": "XMLHttpRequest"} if data else {})})
    with urlopen(request, timeout=60) as answer:
        body = answer.read(20_000_000)
    time.sleep(1)
    return body


def doc(body, encoding="utf-8"):
    from lxml import html
    return html.fromstring(body, parser=html.HTMLParser(encoding=encoding))


def has(node, name):
    return node.xpath(f'.//*[contains(concat(" ",normalize-space(@class)," ")," {name} ")]')


def text(node):
    return " ".join(node.text_content().split())


def local(day, pattern, zone):
    return datetime.strptime(day, pattern).replace(tzinfo=ZoneInfo(zone)).astimezone(UTC)


def score(words):
    found = re.fullmatch(r"\s*(\d+)\s*[-:]\s*(\d+)\s*", words or "")
    return [int(found[1]), int(found[2])] if found else None


def row(identifier, start, home, away, result):
    return {"event_id": identifier, "start": start, "home": home.strip(), "away": away.strip(), "score": result}


def german(body):
    out = []
    for e in json.loads(body)["data"]["fixtures"]:
        sides = sorted(e["competitors"], key=lambda c: not c["isHome"])
        state = e["status"]["value"]
        if e["fixtureType"] != "REGULAR" or not e["startTimeUTC"] or state not in ("CONFIRMED", "SCHEDULED"):
            continue
        out.append(row("hbl:" + e["fixtureId"], datetime.fromisoformat(e["startTimeUTC"]).replace(tzinfo=UTC),
                       sides[0]["name"], sides[1]["name"],
                       [int(c["score"]) for c in sides] if state == "CONFIRMED" else None))
    return out


def danish(body):
    out = []
    for n in has(doc(body), "match-program__row"):
        link = n.xpath('.//a[starts-with(@href,"/match/")]/@href')
        day = [text(x) for x in has(n, "match-program__row__date")]
        teams = [text(x) for x in has(n, "match-program__row__team")]
        result = [text(x) for x in has(n, "match-program__row__score")]
        if len(link) == 1 and day and len(teams) == 2 and re.fullmatch(r"\d\d-\d\d-\d\d \d\d:\d\d", day[0]):
            out.append(row("tophaandbold:" + link[0].rsplit("/", 1)[1], local(day[0], "%d-%m-%y %H:%M", "Europe/Copenhagen"),
                           *teams, score(result[0]) if result else None))
    return out


def french(body, year):
    out = []
    for n in has(doc(body), "calendars-listing-item"):
        name = [text(x) for x in has(n, "competition")]
        when = "".join(c for c in unicodedata.normalize("NFKD", " ".join(text(x) for x in has(n, "col-competitions")))
                       if not unicodedata.combining(c)).lower()
        clock = re.search(r"(\d{1,2})\s+([a-z]+)\.?\s+(\d\d)h(\d\d)", when)
        teams = [t for x in has(n, "team-logo") for t in x.xpath("./a/@title")]
        if len(name) != 1 or not re.search(r"StarLigue\s*-\s*J\d{1,2}$", name[0], re.I) or not clock or clock[2] not in MONTHS or len(teams) != 2:
            continue
        month = MONTHS[clock[2]]
        start = datetime(year + (month < 7), month, int(clock[1]), int(clock[3]), int(clock[4]), tzinfo=ZoneInfo("Europe/Paris"))
        result = [text(x) for x in has(n, "scores")]
        done = "finish" in n.get("class", "").split() and len(result) == 1
        out.append(row("lnh:" + n.get("id"), start.astimezone(UTC), *teams, score(result[0]) if done else None))
    return out


def spanish(body):
    out = []
    for g in has(doc(body, "iso-8859-1"), "goals-result"):
        n = g.getparent()
        teams = [x.strip("/").split("/")[1] for x in g.xpath("./a/@href")]
        link = n.xpath('.//a[contains(@href,"estadisticas/")]/@href')
        head = [text(x) for x in n.xpath('./span[@class="head"]')]
        state = [text(x) for x in n.xpath('./span[@class="enlaces"]')]
        clock = re.match(r"\d\d/\d\d/\d{4} - \d\d:\d\d", head[0]) if head else None
        if len(teams) != 2 or not link or not clock:      # a postponed match has no date yet
            continue
        goals = [text(x) for x in g.xpath("./span/b")]
        done = state and "Partido finalizado" in state[0] and len(goals) == 2 and all(x.isdigit() for x in goals)
        out.append(row("asobal:" + link[0].strip("/").split("/")[-1], local(clock[0], "%d/%m/%Y - %H:%M", "Europe/Madrid"),
                       *teams, [int(x) for x in goals] if done else None))
    return out


def swedish(body, year):
    """Profixio serves the latest or the next 25 matches."""
    page, out, day = body.decode("utf-8"), [], None
    if f"Season {year}-{(year + 1) % 100:02d}" not in page:
        raise ValueError("another season")
    parts = re.split(r'<li wire:key="listkamp_(\d+)">', page)
    for identifier, card in zip(parts[1::2], parts[2::2]):
        found = re.search(r"\b([A-Z][a-z]{2}) (\d{1,2}), (20\d\d)\b", card)
        day = " ".join(found.groups()) if found else day
        clock = set(re.findall(r">\s*(\d\d:\d\d)\s*<", card))
        teams = re.findall(r'/teams/\d+"[^>]*>\s*<!--\[if BLOCK\]><!\[endif\]-->\s*([^<>]+)', card)
        goals = dict(re.findall(r"(home|away)goals:\s*'(\d{1,3})'", card))
        if not day or len(clock) != 1 or len(teams) != 2:
            continue
        done = "hasResult: true" in card and len(goals) == 2 and not re.search(r"(hasOvertime|isWalkover|hasPenalties):\s*true", card)
        out.append(row("profixio:" + identifier, local(f"{day} {clock.pop()}", "%b %d %Y %H:%M", "Europe/Stockholm"),
                       *map(unescape, teams), [int(goals["home"]), int(goals["away"])] if done else None))
    return out


def fetch_german(year):
    first = json.loads(get(HBL))["data"]
    identifier = next(s["seasonId"] for s in first["seasons"]["seasons"] if s["year"] == year)
    state = base64.urlsafe_b64encode(zlib.compress(json.dumps(
        {"l": "de-DE", "s": identifier, "z": "RESULTS"}).encode())).decode().rstrip("=")
    return german(get(f"{HBL}&seasonId={identifier}")) + german(get(f"{HBL}&state={state}&seasonId={identifier}"))


def fetch_french(year):
    require_private_config()
    page = get("https://www.lnh.fr/daikin-starligue/calendrier").decode("utf-8")
    identifier = re.search(rf'<option value="(\d+)"[^>]*>\s*{year} / {year + 1}', page)[1]
    return french(get("https://www.lnh.fr/ajaxpost1", {
        "univers": "d1-26623", "key": CONFIG["french_form_key"], "seasons_id": identifier, "days_id": "all", "teams_id": "all",
        "current_month": "all", "type": "all", "type_id": "all", "contents_controller": "sportsCalendars",
        "contents_action": "index_ajax", "cache": "yes", "cacheKeys": "univers,contents_controller,contents_action,type,"
        "type_id,club_period,club_scope,seasons_id,competitions_id,days_id,teams_id,current_month"}), year)


def fetch_spanish(year):
    return [r for n in range(1, 31) for r in spanish(get(f"https://asobal.es/liga/calendario/{n}/")) if season(r["start"]) == year]


def fetch_swedish(year):
    league, category = SWEDEN[year]
    url = f"https://www.profixio.com/app/lx/competition/leagueid{league}/category/{category}?t=schedule&f="
    return swedish(get(url + "played"), year) + swedish(get(url + "upcoming"), year)


SOURCES = {"de-hbl": fetch_german, "dk-herreligaen": lambda year: danish(get("https://tophaandbold.dk/kampprogram/herreligaen")),
           "fr-starligue": fetch_french, "es-asobal": fetch_spanish, "se-handbollsligan": fetch_swedish}


def names(teams):
    return {(key.split(":")[0], alias): key for key, team in teams.items() for alias in (*team["aliases"], team["name"])}


def merge(stored, fetched, teams, now):
    """New results, fixtures ahead and things to look at. A stored result changes only when its own source corrects it within FINAL."""
    known, new, ahead, problems = names(teams), [], {}, []
    pairs = {(r["league"], season(hbt.utc(r["start_utc"])), r["home_team_id"], r["away_team_id"]): r for r in stored}
    for league, rows in fetched.items():
        for r in sorted(rows, key=lambda r: r["start"]):
            home, away = known.get((league, r["home"])), known.get((league, r["away"]))
            if not home or not away or home == away:
                problems.append(f"{league}: unknown team {r['home']} – {r['away']}")
                continue
            key, old = (league, season(r["start"]), home, away), None
            old = pairs.get(key)
            if r["score"] is None:
                if not old and r["start"] > now:
                    ahead[key] = {"event_id": r["event_id"], "league": league, "start_utc": r["start"].isoformat(),
                                  "home_team_id": home, "away_team_id": away, "phase": "regular"}
                continue
            if set(r["score"]) in FORFEITS or r["start"] + PLAYED > now:
                continue
            if old:
                again = abs(hbt.utc(old["start_utc"]) - r["start"]) > timedelta(days=2) and old["event_id"] != r["event_id"]
                if not again and [int(old["home_goals"]), int(old["away_goals"])] != r["score"]:
                    if now - min(r["start"], hbt.utc(old["start_utc"])) <= FINAL and old["event_id"] == r["event_id"]:
                        old["home_goals"], old["away_goals"] = r["score"]
                        continue
                    problems.append(f"{league}: {home} – {away} stored {old['home_goals']}:{old['away_goals']}, source {r['score']}")
                continue
            pairs[key] = dict(event_id=r["event_id"], league=league, start_utc=r["start"].isoformat(), home_team_id=home,
                              away_team_id=away, home_goals=r["score"][0], away_goals=r["score"][1])
            new.append(pairs[key])
    return new, sorted((f for k, f in ahead.items() if k not in pairs), key=lambda f: (f["start_utc"], f["event_id"])), sorted(set(problems))


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8", newline="")
    os.replace(temporary, path)


def save(path, rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, hbt.FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(sorted(rows, key=lambda r: (hbt.utc(r["start_utc"]), r["event_id"])))
    write(path, out.getvalue())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("scores", "teams", "fixtures"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only", action="append", choices=sorted(SOURCES), help="read only this league; may be repeated")
    a = parser.parse_args()
    now, fetched, failed = datetime.now(UTC), {}, []
    with a.scores.open(encoding="utf-8", newline="") as file:
        stored = list(csv.DictReader(file))
    for league, source in SOURCES.items():      # one broken page never stops the other leagues
        if a.only and league not in a.only:
            continue
        try:
            try:
                fetched[league] = source(season(now))
            except Exception:       # a page is often back in a moment
                time.sleep(20)
                fetched[league] = source(season(now))
            if not fetched[league]:
                failed.append(f"{league}: the source returned no match")
        except Exception as error:
            failed.append(f"{league}: {type(error).__name__}: {str(error)[:120]}")
    before = [dict(r) for r in stored]
    new, ahead, more = merge(stored, fetched, json.loads(a.teams.read_text(encoding="utf-8")), now)
    if a.fixtures.exists():     # an unread league keeps its last fixtures; a pick still needs a price at the same time
        broken = {f.split(":")[0] for f in failed} | (set(SOURCES) - set(a.only) if a.only else set())
        kept = [f for f in json.loads(a.fixtures.read_text(encoding="utf-8")) if f["league"] in broken and hbt.utc(f["start_utc"]) > now]
        ahead = sorted(ahead + kept, key=lambda f: (f["start_utc"], f["event_id"]))
    if not a.dry_run:
        if new or stored != before:
            save(a.scores, stored + new)
        write(a.fixtures, json.dumps(ahead, indent=1) + "\n")
    count = lambda rows: {k: sum(r["league"] == k for r in rows) for k in SOURCES}
    print(json.dumps({"stored": len(stored), "new": count(new), "fixtures": count(ahead), "corrected": sum(a != b for a, b in zip(stored, before)),
                      "problems": more, "failed": failed},
                     indent=1, ensure_ascii=False))
    return 1 if failed or more else 0


if __name__ == "__main__":
    raise SystemExit(main())
