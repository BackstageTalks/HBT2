"""Slovak pre-match prices from Pulse: Niké, Tipsport and Fortuna, 1X2 and total goals.

Only these prices make a pick. The assigned HBT Pulse key is used only for handball. GAP retains the conservative
existing request pace. A run asks only on a day with a match still to come, at most PAGES pages per bookmaker and
CALLS_A_DAY including this key's durable private research receipts and never more than MONTH of a calendar month. The whole ordinary run is reserved before its
first request; the ordinary usage ledger remains separate from research receipts. The key is never printed.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import gzip
import json
import os
from pathlib import Path
import re
import time
import unicodedata
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import hbt
import hbt_sk
from hbt_pulse_budget import DAILY_CAP, room
from hbt_offer import day_of
from hbt_runtime import private_path

HOST, KEY = "https://api.pulsescore.net/api", "PULSE_HBTBT"
BOOKS = {"nike-sk": "Niké", "tipsport": "Tipsport", "fortuna-sk": "Fortuna"}
# names.json: the bookmakers' names of leagues and teams, each proved by results with the same day and score.
# Tipsport keeps men and women under one league name; there "Ž" is added to the league of a women's match.
def leagues():
    return json.loads(private_path("names.json").read_text(encoding="utf-8"))["leagues"]
PAGES, GAP, CALLS_A_DAY = 4, 125, DAILY_CAP
LONGEST = timedelta(minutes=30)     # no run takes longer, so none crosses into the next UTC month
MONTH = 500      # the whole plan of this key; owner decision of 30 December 2026
RUN = len(BOOKS) * (PAGES + 1)      # one retry per bookmaker
NATIONS = "wc-men"      # hbt_nations.py; its source does not know the hour of a match, see retime()
NEAR = timedelta(minutes=45)       # maximum allowed time difference
WOMEN_LEAGUE = re.compile(r"women|žen|ladies|femeni|femini|\bŽ$", re.I)
WOMEN = re.compile(r"\s\(?(Ž|ženy|W|Women)\.?\)?\s*$", re.I)      # Tipsport keeps women in the same league name


# A second team or a youth team is another team. Every spelling of "second" is one mark.
OTHER_TEAM = re.compile(r"^(u\d{1,2}|jun\w*|jug\w*|youth|academy|akadem\w*|dorost\w*|mladez\w*|rez\w*|reserves?|res|amateure?)$")
SECOND = {"ii": "2", "b": "2", "2": "2", "iii": "3", "c": "3", "3": "3", "iv": "4"}
# A league name we have not met must at least name the country. Cups, friendlies and youth are other competitions.
COUNTRY = {k: re.compile(r"\b(" + v + ")") for k, v in dict(
    de="german|nemeck", dk="denmark|danish|dansk", fr="france|french|francuz|francouz", es="spain|spanish|spanie|spanel", se="swed|sved", no="norw|norsk|nors",
    pl="poland|polish|pols", pt="portug", ch="switz|swiss|svajciar|svycar", hu="hungar|madar", cz="czech|cesk", sk="slovak|slovensk", at="austria|rakus",
    si="slovenia|slovin", ro="roman|rumun", hr="croat|chorvat", ru="russia|rusk", **{"is": "iceland|island"}, nl="netherl|holland|holandsk|nizozem", ua="ukra", wc=r"world|svet|ms\b").items()}
OTHER_CUP = re.compile(r"\b(cup|pohar\w*|friendly|friendlies|pratelsk\w*|priatelsk\w*|u ?\d\d|youth|junior\w*|juniors|dorost\w*|mladez\w*|super ?cup|play ?off|playoff)\b")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):    # the key must not travel to another host
        return None


def plain(name):
    text = unicodedata.normalize("NFKD", name.replace("ß", "ss").replace("ø", "o").replace("æ", "ae").replace("Ø", "O").replace("Æ", "Ae"))
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c)).lower()))


def words(name):
    """Long words only, without club shortcuts, so the same club matches in every spelling."""
    text = re.sub(r"(?<=[aou])e(?=[bcdfghklmnprstvwz])", "", plain(name))      # e.g. Daemmerhain, Fuehlstern
    return " ".join(w for w in re.findall(r"[a-z]+", text) if len(w) > 3)


def marks(name):
    """What makes it another team of the club: II, B, U19, reserve."""
    all_words = plain(name).split()
    return frozenset(SECOND.get(w, w) for n, w in enumerate(all_words, 1)
                     if w in SECOND and (w not in ("b", "c") or n == len(all_words)) or OTHER_TEAM.match(w))


def team_index(teams, league):
    """Whole names first, then long words. A spelling shared by two teams of the league is left out."""
    exact, loose = {}, {}
    for key, team in teams.items():
        if key.startswith(league + ":"):
            for name in (team["name"], *team["aliases"]):
                exact.setdefault((plain(name), marks(name)), set()).add(key)
                loose.setdefault((words(name), marks(name)), set()).add(key)
    single = lambda d: {k: next(iter(v)) for k, v in d.items() if len(v) == 1 and k[0]}
    return single(exact), single(loose)


def find(name, index, strict=False):
    """strict: the whole name or all its long words; one shared word is not enough."""
    exact, loose = index
    if WOMEN.search(name):
        return None
    same = marks(name)
    if (plain(name), same) in exact:
        return exact[plain(name), same]
    if (words(name), same) in loose:
        return loose[words(name), same]
    if strict:
        return None
    wanted = set(words(name).split())
    hits = {key for (known, other), key in loose.items() if other == same and wanted & set(known.split())}
    return hits.pop() if len(hits) == 1 else None


def own(league, ours):
    text = plain(league)
    text = text.replace("world cup", "world") if ours == NATIONS else text
    return bool(COUNTRY[ours[:2]].search(text)) and not OTHER_CUP.search(text)


def on(x):
    return isinstance(x, dict) and x.get("isActive") is True and x.get("suspended") is not True


def prices(market, sides):
    """All sides of one open market with a usable price, or None."""
    out = {}
    for s in market.get("selections") or []:
        if not on(s):
            return None
        side = s.get("canonicalOutcome")
        if not isinstance(side, str) or side not in sides or side in out or not hbt.positive_decimal(s.get("odds")):
            return None
        out[side] = float(s["odds"])
    return {name: out[side] for side, name in sides.items()} if set(out) == set(sides) else None


def snapshot(event):
    out, lines = {}, []
    for m in event.get("markets") or []:
        if not on(m) or m.get("period") != "FULL_TIME":
            continue
        if m.get("canonicalMarket") == "MATCH_RESULT" and m.get("line") is None:
            p = prices(m, {"HOME": "home", "DRAW": "draw", "AWAY": "away"})
            if p and "1x2" in out:
                return {}       # two different match markets: do not guess
            if p:
                out["1x2"] = p
        elif m.get("canonicalMarket") == "OVER_UNDER" and not m.get("subject"):
            p, line = prices(m, {"OVER": "over", "UNDER": "under"}), m.get("line")
            if p and type(line) in (int, float) and line % 1 == .5 and 30 < line < 90:
                lines.append((abs(1 / p["over"] - 1 / p["under"]), line, p))
    if lines:
        _, line, p = min(lines, key=lambda x: x[:2])        # the main line is the most balanced one
        out["total"] = {"line": line, **p}
    return out


def parse(book, events, fixtures, teams, now):
    """Snapshots for hbt_offer. A match is joined by league, both teams, the local day and a start within NEAR;
    two possible matches mean no price. At least one team must match by its whole name.
    A league name we have not met is tried only against our leagues of the same country and sex this bookmaker has no name for
    yet, never for a cup or youth, and there both teams must match by the whole name."""
    strict = hbt_sk.enabled()
    if strict and book not in hbt_sk.BOOKS:
        return [], []
    ours = {}
    for f in fixtures:
        ours.setdefault((f["home_team_id"], f["away_team_id"]), []).append(f)
    index, out, unknown = {l: team_index(teams, l) for l in {f["league"] for f in fixtures}}, [], []
    joined = Counter()
    league_names = leagues()[book]
    new = sorted(set(index) - set(league_names.values()))
    for e in events:
        try:
            start = hbt.utc(e["startTime"])
            changed, read = hbt.utc(e["updatedAt"]), hbt.utc(e.get("read_utc") or now.isoformat())
            names = [str(e["home"]), str(e["away"])]
            marked = any(WOMEN.search(n) for n in names)
            women = book == "tipsport" and marked
            league = league_names.get(e["league"] + (" Ž" if women else ""))
            female = marked or bool(WOMEN_LEAGUE.search(e["league"]))
            if league and league.endswith("women") != female:
                continue
            names = [WOMEN.sub("", n).strip() for n in names]      # the league already says it
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        if e.get("live") is not False or start <= now or day_of(start) != day_of(now):
            continue
        found = []
        for l in [league] if league in index else [] if league else [l for l in new if l.endswith("women") == female and own(e["league"], l)]:
            pair, sure = tuple(find(n, index[l]) for n in names), [find(n, index[l], strict=True) for n in names]
            if None not in pair and (all(sure) if not league else any(sure)):
                found += ours.get(pair, [])
                if l == NATIONS and pair[::-1] in ours:        # a neutral court: either team may be written first
                    found += [dict(f, turned=True) for f in ours[pair[::-1]]]
        found = [f for f in found if (f["league"] == NATIONS or abs(hbt.utc(f["start_utc"]) - start) <= NEAR) and day_of(hbt.utc(f["start_utc"])) == day_of(start)]
        fixture = found[0] if len(found) == 1 else None
        if not fixture:
            if not league:
                continue
            unknown.append(f"{BOOKS[book]}: {' – '.join(names)} ({league})")
            continue
        joined[fixture["event_id"]] += 1
        # A conflicting second event still makes this fixture ambiguous.
        source = hbt_sk.receipt(book, e) if strict else None
        if strict and source is None:
            continue
        found = snapshot(e)
        if fixture.get("turned") and "1x2" in found:
            found["1x2"] = dict(found["1x2"], home=found["1x2"]["away"], away=found["1x2"]["home"])
        if found and changed <= read + timedelta(minutes=2) and read - changed <= timedelta(hours=6):
            out.append(dict(event_id=fixture["event_id"], start_utc=fixture["start_utc"], settlement="regular_time", bookmaker=hbt_sk.BOOKS[book] if strict else BOOKS[book],
                            observed_utc=read.isoformat(), book_start_utc=start.isoformat(), book_changed_utc=changed.isoformat(),
                            **({"sk_source": source} if strict else {}), **found))
    # one bookmaker, two offers of one match, even a closed one: do not guess
    return [q for q in out if joined[q["event_id"]] == 1], unknown


def ask(book, page, key, opener=None):
    request = Request(f"{HOST}/{book}/handball/events?limit=30&page={page}", headers={
        "X-Secret": key, "Accept": "application/json", "Accept-Encoding": "gzip", "User-Agent": "BlinQ-HBT/1.0"})
    with (opener or build_opener(NoRedirect())).open(request, timeout=40) as answer:
        raw = answer.read(16_000_000)
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def board(book, key, opener=None, pause=time.sleep, clock=lambda: datetime.now(timezone.utc)):
    """Every page of one bookmaker: events, requests spent, and what went wrong."""
    events, spent, page, again = [], 0, 1, False
    while page <= PAGES:
        if spent:
            pause(GAP)
        spent += 1
        try:
            body = ask(book, page, key, opener)
            # A conflicting page invalidates the source, even if its events are malformed.
            if hbt_sk.enabled() and isinstance(body, dict) and not hbt_sk.country_agrees(body):
                return [], spent, f"{BOOKS[book]}: inconsistent bookmaker country"
            found, more = body["events"], body.get("hasNextPage")
            if not isinstance(found, list):
                raise ValueError
        except Exception as error:      # the text of an error may hold the request, so only its kind is kept
            code = error.code if isinstance(error, HTTPError) else None
            if again or (code is not None and code != 429 and code < 500):
                return events, spent, f"{BOOKS[book]}: {f'HTTP {code}' if code else type(error).__name__}"
            again = True
            continue
        read = clock().isoformat()
        events += [dict(e, read_utc=read) for e in found if isinstance(e, dict)]
        if type(more) is not bool:
            return events, spent, f"{BOOKS[book]}: the answer does not say whether more pages follow"
        if not more:
            return events, spent, None
        if not found:
            return events, spent, f"{BOOKS[book]}: an empty page before the last one"
        page += 1
    return events, spent, f"{BOOKS[book]}: more than {PAGES} pages"


HEADROOM_WARNING = "prices: insufficient monthly headroom for one full reservation per remaining day"


def low_headroom(day, spent, reserve):
    """Estimate a full reservation every remaining UTC day, without changing limits."""
    from calendar import monthrange
    remaining = monthrange(day.year, day.month)[1] - day.day
    return spent + remaining * reserve > MONTH


def pace(day):
    """How much of the month may be gone when a run of this day starts. Busy days must not empty the month early."""
    days = ((day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).day
    return MONTH * day.day // days


def wanted(fixtures, now):
    return any(hbt.utc(f["start_utc"]) > now and day_of(hbt.utc(f["start_utc"])) == day_of(now) for f in fixtures)


def collect(fixtures, teams, usage, save_usage, now=None, opener=None, pause=time.sleep, research_usage=None):
    """usage: {day, calls, month, month_calls}. save_usage must be durable before the first request.

    Returns quotes, usage, notes (need a look) and info (normal: a missing bookmaker, a match we do not know)."""
    clock = (lambda: now) if now else (lambda: datetime.now(timezone.utc))
    today = str(day_of(clock()))
    utc = clock().astimezone(timezone.utc)      # the provider counts calendar months in UTC
    month = f"{utc:%Y-%m}"
    spent = usage.get("month_calls", 0) if usage.get("month") == month else 0
    usage = {"day": today, "calls": usage["calls"] if usage.get("day") == today and type(usage.get("calls")) is int else 0,
             "month": month, "month_calls": spent}
    if not wanted(fixtures, clock()):
        return [], usage, [], ["no match to come today, no request sent"]
    key = os.environ.get(KEY, "").strip()
    try:
        research = research_usage(today) if research_usage is not None else 0
    except (ValueError, TypeError, OSError):
        return [], usage, ["prices: invalid research receipts, no request sent"], []
    active = tuple(b for b in BOOKS if not hbt_sk.enabled() or b in hbt_sk.BOOKS)
    reserve = len(active) * (PAGES + 1)
    if not key or not room(usage["calls"], research, reserve):
        return [], usage, [f"prices: {'no key ' + KEY if not key else 'daily limit'}, no request sent"], []
    if type(spent) is not int or spent < 0 or spent + reserve > MONTH:
        return [], usage, ["prices: monthly limit, no request sent"], []
    if f"{utc + LONGEST:%Y-%m}" != month:
        return [], usage, [], ["prices: the UTC month ends within minutes, no request sent"]
    if spent >= pace(utc.date()):
        info = ["prices: the share of the month for today is used, no request sent"]
        if low_headroom(utc.date(), spent, reserve):
            info.append(HEADROOM_WARNING)
        return [], usage, [], info
    before = usage["calls"]
    usage.update(calls=before + reserve, month_calls=spent + reserve)
    save_usage(usage)
    with ThreadPoolExecutor(len(active)) as pool:
        answers = dict(zip(active, pool.map(lambda b: board(b, key, opener, pause, clock), active)))
    made = sum(count for _, count, _ in answers.values())
    usage.update(calls=before + made, month_calls=spent + made)
    save_usage(usage)
    quotes, info, failed, seen = [], [], 0, clock()
    for book, (events, _, problem) in answers.items():
        rows, unknown = parse(book, events, fixtures, teams, seen)
        quotes += rows
        info += [f"{BOOKS[book]}: {len(events)} matches, {len(rows)} ours"] + ([problem] if problem else []) + [f"not joined: {x}" for x in unknown]
        failed += bool(problem)
    if low_headroom(utc.date(), usage["month_calls"], reserve):
        info.append(HEADROOM_WARNING)
    return quotes, usage, ["prices: no bookmaker answered well"] if failed == len(active) and not quotes else [], info
