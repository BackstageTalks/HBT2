"""Bounded, manual, private HBT-only research of recent Pulse result pages.

No production ledger, odds, model, feeds or publication are involved. A bookmaker
result is research evidence, not an official result or a canonical match join.
One immutable private receipt is pushed before every physical request. No automatic retry.
One separately confirmed same-day credential retest may append a second receipt.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unicodedata
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, Request
from zoneinfo import ZoneInfo

import sport_state
from hbt_pulse_budget import DAILY_CAP, MAX_RESEARCH_DAILY, MAX_RESEARCH_PAGES, ROOT, RESEARCH_BOOKS, research_receipts, research_reserved, room
from hbt_pulse import RUN as ORDINARY_RUN

REPO = "BackstageTalks/hbt"
CODE_REPO = "BackstageTalks/HBT2"
BRANCH = "hbt-state"
HOST = "https://api.pulsescore.net/api"
# Winamax has no documented final query filter (check row settlement instead).
BOOKS = {"tipsport": True, "doxxbet-sk": True, "winamax": False}
LIMIT = 30
MAX_PAGES = MAX_RESEARCH_PAGES
MAX_DAILY = MAX_RESEARCH_DAILY
assert set(BOOKS) == RESEARCH_BOOKS
MAX_BYTES = 16_000_000
LOCAL = ZoneInfo("Europe/Bratislava")
PACE = 2.1  # stricter than the documented PRO 1 req/sec per bookmaker
ID = re.compile(r"[A-Za-z0-9._:-]{1,120}\Z")
INT = re.compile(r"(?:0|[1-9][0-9]*)\Z")


class Stop(ValueError):
    """Safe failure. Exception text is never included in public logs."""


def require(condition):
    if not condition:
        raise Stop("invalid research evidence")


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def moment(value):
    require(isinstance(value, str) and len(value) <= 64)
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(t.utcoffset() is not None)
    return t.astimezone(timezone.utc)


def day_of(dt):
    return dt.astimezone(LOCAL).date().isoformat()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def unique_pairs(pairs):
    data = {}
    for k, v in pairs:
        require(k not in data)
        data[k] = v
    return data


def reject_constant(_):
    raise Stop("non-finite JSON")


def read_json(raw):
    return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=reject_constant)


def valid_text(v, maximum=300):
    return isinstance(v, str) and bool(v.strip()) and len(v) <= maximum and not any(ord(ch) < 32 for ch in v)


def integer(v, bound=199):
    if isinstance(v, str) and len(v) <= 3 and INT.fullmatch(v):
        v = int(v)
    require(type(v) is int and 0 <= v <= bound)  # bool is not an integer observation
    return v


def rate_headers(headers):
    """The documented rate window is seconds, not daily/monthly remaining.

    This checks the declared PRO pace, never infers entitlement from the header:
    BASIC has the same 1/sec window. Owner must confirm the assigned HBT PRO key.
    Any other/missing/ambiguous header stops all books after the reserved attempt.
    """
    values = []
    for name in ("X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"):
        got = headers.get_all(name)
        require(isinstance(got, list) and len(got) == 1 and isinstance(got[0], str) and INT.fullmatch(got[0]))
        require(len(got[0]) <= 4)
        values.append(int(got[0]))
    limit, left, reset = values
    require(limit == 1 and reset == 1 and 0 <= left <= limit)
    return {"limit": limit, "remaining_in_window": left, "window_seconds": reset}


def url(book, page):
    require(book in BOOKS and type(page) is int and 1 <= page <= MAX_PAGES)
    query = {"sport": "handball", "limit": LIMIT, "page": page}
    if BOOKS[book]:
        query["final"] = "true"
    return f"{HOST}/{book}/results?" + urlencode(query)


def fetch(book, page, key, opener=None, stats=None):
    if stats is not None:
        stats.reason = "missing-key"
    require(bool(key))
    target = url(book, page)
    request = Request(target, headers={"X-Secret": key, "Accept": "application/json",
                                       "Accept-Encoding": "gzip", "User-Agent": "BlinQ-HBT-result-research/1.0"}, method="GET")
    # No redirect, fallback key, automatic retry or error body logging.
    if stats is not None:
        stats.reason = "transport"
        stats.http_status = None
    try:
        with (opener or build_opener(sport_state.NoRedirect())).open(request, timeout=40) as answer:
            if stats is not None:
                stats.set_http(answer.status)
                stats.reason = "http"
            require(answer.status == 200)
            if stats is not None:
                stats.reason = "redirect"
            require(answer.geturl() == target)
            if stats is not None:
                stats.reason = "header"
            rate = rate_headers(answer.headers)
            encoding = (answer.headers.get("Content-Encoding") or "identity").strip().lower()
            require(encoding in ("gzip", "identity"))
            if stats is not None:
                stats.reason = "transport"
            raw = answer.read(MAX_BYTES + 1)
            if stats is not None:
                stats.reason = "shape"
    except HTTPError as error:
        if stats is not None:
            stats.set_http(error.code)
            stats.reason = "http"
        raise
    require(len(raw) <= MAX_BYTES)
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
            raw = gz.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES)
    return read_json(raw), hashlib.sha256(raw).hexdigest(), len(raw), rate


def page_envelope(body, page, previous_total=None):
    require(isinstance(body, dict) and ("sport" not in body or body["sport"] == "handball"))
    require(type(body.get("page")) is int and body["page"] == page)
    require(type(body.get("limit")) is int and body["limit"] == LIMIT)
    total, pages = body.get("total"), body.get("totalPages")
    require(type(total) is int and total >= 0 and type(pages) is int and pages >= 0)
    require(previous_total is None or total == previous_total)
    expected = (total + LIMIT - 1) // LIMIT
    require(pages == expected or (total == 0 and pages == 1))
    require((total == 0 and page == 1) or page <= pages)
    more = page < pages
    require(body.get("hasNextPage") is more and body.get("hasPrevPage") is (page > 1))
    rows = body.get("results")
    require(isinstance(rows, list) and len(rows) == max(0, min(LIMIT, total - (page - 1) * LIMIT)))
    require(all(isinstance(x, dict) and x.get("sport") == "handball" for x in rows))
    require(all(isinstance(x.get("eventId"), str) and ID.fullmatch(x["eventId"]) for x in rows))
    ids = {x["eventId"] for x in rows}
    require(len(ids) == len(rows))
    return rows, total, more, ids


def label(v):
    if not isinstance(v, (str, int)) or isinstance(v, bool):
        return ""
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in unicodedata.normalize("NFKD", str(v).lower()) if not unicodedata.combining(c)))


HALF_LABELS = ({"1", "1h", "1sthalf", "firsthalf", "1remt", "1eremt", "1remitemps", "1eremitemps", "1halbzeit"},
               {"2", "2h", "2ndhalf", "secondhalf", "2demt", "2ememt", "2demitemps", "2ememitemps", "2halbzeit"})


def half_scores(periods, ft):
    """Only exactly two regular halves, never derive HT from FT or cumulative sets."""
    try:
        require(isinstance(periods, dict))
        if "scheduled" in periods:
            require(type(periods["scheduled"]) is int and periods["scheduled"] == 2)
        if "labels" in periods:
            labels = periods["labels"]
            require(isinstance(labels, list) and len(labels) == 2 and all(label(v) in HALF_LABELS[i] for i, v in enumerate(labels)))
        home, away = periods.get("home"), periods.get("away")
        require(isinstance(home, list) and isinstance(away, list) and len(home) == len(away) == 2)
        h1, h2 = map(integer, home)
        a1, a2 = map(integer, away)
        require((h1 + h2, a1 + a2) == ft and (h1 + a1) > 0 and (h2 + a2) > 0)
        return {"home_h1": h1, "away_h1": a1, "home_h2": h2, "away_h2": a2}
    except (Stop, ValueError, TypeError):
        return None


def normalize(book, row, now):
    """Unlinked evidence only. Preserve finals lacking a coherent pair of halves."""
    try:
        require(row["sport"] == "handball" and row.get("live") is not True)
        require(all(valid_text(row.get(k)) for k in ("league", "home", "away")) and row["home"] != row["away"])
        country = row.get("country")
        require(country is None or valid_text(country))
        start = moment(row.get("startTime"))
        require(now - timedelta(days=30) <= start <= now - timedelta(hours=1))
        stamp = row.get("updatedAt")
        if stamp is not None:
            stamp = moment(stamp)
            require(start <= stamp <= now + timedelta(minutes=2))
        state = row.get("settlement")
        require(isinstance(state, dict) and state.get("final") is True and state.get("inPlay") is False)
        require(state.get("state", "final") == "final" and state.get("delisted") is not True)
        clock = row.get("matchClock") or {}
        additional = row.get("moreInfo") or {}
        require(isinstance(clock, dict) and isinstance(additional, dict) and clock.get("running") is not True)
        # Administrative results, retirements, walkovers and abandoned games are not reliable scores.
        fields = [clock.get(k) for k in ("period", "periodId", "phase", "status", "statusName")]
        fields += [additional.get(k) for k in ("resultPart", "resultStatus", "status", "statusName", "eventState", "endedHow", "endReason")]
        fields += [state.get(k) for k in ("reason", "endedHow", "endedBy", "endReason", "status", "statusName", "resultStatus")]
        fields += [row.get(k) for k in ("status", "statusName", "resultStatus", "endedHow", "endReason")]
        administrative = ("retired", "retirement", "walkover", "abandon", "cancel", "forfeit", "forfait", "suspend", "void", "withdraw", "postpon", "administrativ", "technicalwin", "defaultwin", "notplayed", "kontum", "skrec")
        for field in fields:
            values = [field] if not isinstance(field, dict) else [field.get(k) for k in ("name", "type", "status", "description", "reason", "code")]
            require(not any(word in label(v) for v in values for word in administrative))
        for context in (row, clock, additional, state):
            require(not any(context.get(k) is True for k in ("retired", "walkover", "abandoned", "forfeit", "cancelled", "canceled", "administrative", "finalScoreUnconfirmed", "endUnproven", "delisted")))
        score = row.get("score")
        require(isinstance(score, dict))
        ft = (integer(score.get("home")), integer(score.get("away")))
        require(sum(ft) > 0)
        halves = half_scores(row.get("periodScores"), ft)
        # The provider result service can be wrong: official match identity/score and
        # half sums must be cross-checked before any later canonical DB import.
        return {"bookmaker": book, "provider_event_id": row["eventId"], "sport": "handball",
                "league": row["league"], "country": country, "home": row["home"], "away": row["away"],
                "start_utc": iso(start), "provider_updated_utc": iso(stamp) if stamp else None,
                "final_home": ft[0], "final_away": ft[1], "halves": halves,
                "quality": "provider_final_two_halves_unlinked" if halves else "provider_final_halves_held_unlinked",
                "canonical_event_id": None}
    except (Stop, KeyError, TypeError, ValueError, OverflowError):
        return None


@dataclass
class Stats:
    attempts: int = 0
    pages: int = 0
    finals: int = 0
    halves: int = 0
    held: int = 0
    reason: str = "config"
    http_status: int | None = None

    def set_http(self, code):
        self.http_status = code if type(code) is int and 100 <= code <= 599 else None


class PrivateArchive:
    """Only private HBT state branch, nonforce CAS, no access to public writes."""
    def __init__(self, path):
        repo, token = sport_state.credentials()
        require(repo == REPO)
        sport_state.verify_private(repo, token)
        self.path = Path(path)
        self.path.mkdir()
        sport_state.git(self.path, "init", "-q")
        sport_state.git(self.path, "config", "core.hooksPath", "/dev/null")
        self.remote = f"https://github.com/{REPO}.git"
        sport_state.git(self.path, "remote", "add", "origin", self.remote)
        sport_state.git(self.path, "fetch", "--depth=1", "--no-tags", "origin", f"refs/heads/{BRANCH}", authenticated=True)
        sport_state.git(self.path, "checkout", "-q", "-b", BRANCH, "FETCH_HEAD")
        require(self.remote_sha() == self.head())
        # An absent/corrupt ordinary budget is a blocker, not a reset. Research
        # has an independent per-day receipt cap, never changes usage.json.
        p = self.path / "usage.json"
        require(p.is_file() and not p.is_symlink())
        self.ordinary_usage = read_json(p.read_bytes())
        require(isinstance(self.ordinary_usage, dict) and type(self.ordinary_usage.get("calls")) is int and 0 <= self.ordinary_usage["calls"] <= DAILY_CAP)
        require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.ordinary_usage.get("day", "")))
        datetime.fromisoformat(self.ordinary_usage["day"])

    def head(self):
        sha = sport_state.git(self.path, "rev-parse", "HEAD").decode().strip()
        require(re.fullmatch(r"[a-f0-9]{40}", sha))
        return sha

    def remote_sha(self):
        ref = f"refs/heads/{BRANCH}"
        result = sport_state.git(self.path, "ls-remote", "--heads", "origin", ref, authenticated=True).decode().splitlines()
        require(len(result) == 1)
        sha, reported = result[0].split("\t")
        require(re.fullmatch(r"[a-f0-9]{40}", sha) and reported == ref)
        return sha

    def safe_path(self, rel):
        require(rel.is_relative_to(ROOT) and not any(p in ("", ".", "..") for p in rel.parts))
        p = self.path
        for segment in rel.parts:
            p = p / segment
            require(not p.is_symlink())
        return p

    def verify_clean(self):
        require(sport_state.git(self.path, "remote", "get-url", "origin").decode().strip() == self.remote)
        require(sport_state.git(self.path, "branch", "--show-current").decode().strip() == BRANCH)
        require(not sport_state.git(self.path, "status", "--porcelain"))
        require(self.head() == self.remote_sha())

    def append(self, rel, raw):
        self.verify_clean()
        target = self.safe_path(rel)
        require(not target.exists())
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        sport_state.git(self.path, "add", "--", rel.as_posix())
        require(sport_state.git(self.path, "diff", "--cached", "--name-only").decode().splitlines() == [rel.as_posix()])
        sport_state.git(self.path, "-c", "user.name=BlinQ research", "-c", "user.email=candidate@users.noreply.github.com",
                        "commit", "-qm", "Append private HBT result research evidence")
        # Never retry/force a rejected push. A confirmed remote exact HEAD is
        # required before returning, so a failed reserve never buys a call.
        sport_state.git(self.path, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}", authenticated=True)
        require(self.remote_sha() == self.head())
        require(sport_state.git(self.path, "show", f"HEAD:{rel.as_posix()}") == raw)

    def preflight(self, day, pages):
        require(day_of(datetime.now(timezone.utc)) == day)
        self.verify_clean()
        root = self.safe_path(ROOT / "receipts" / day)
        # One normal research session per Bratislava day. Failed attempts stay reserved.
        require(research_reserved(self.path, day) == 0 and not root.exists() and not self.safe_path(ROOT / "days" / day).exists())
        require(self.ordinary_usage["day"] <= day)
        require(pages * len(BOOKS) <= MAX_DAILY)
        used = self.ordinary_usage["calls"] if self.ordinary_usage["day"] == day else 0
        # Keep at least one complete ordinary-cycle reservation in the existing
        # local production cap; never change that counter or share another key.
        require(room(used, 0, pages * len(BOOKS) + ORDINARY_RUN))

    def reserve(self, day, book, page, run, attempt, now):
        require(book in BOOKS and type(page) is int and 1 <= page <= MAX_PAGES and day_of(now) == day)
        require(isinstance(run, str) and run.isdigit() and isinstance(attempt, str) and attempt.isdigit())
        claims = research_receipts(self.path, day)
        require(not any(name.endswith("-retest.json") for name in claims))
        count = len(claims)
        used = self.ordinary_usage["calls"] if self.ordinary_usage["day"] == day else 0
        require(self.ordinary_usage["day"] <= day and count < MAX_DAILY and day_of(now) == day and room(used, count, 1 + ORDINARY_RUN))
        rel = ROOT / "receipts" / day / f"{book}-{page}.json"
        self.append(rel, json_bytes({"day": day, "bookmaker": book, "page": page, "scope": "handball",
                                     "workflow_run_id": run, "workflow_attempt": attempt, "reserved_utc": iso(now)}))

    def preflight_retest(self, day, book, run):
        """One new manual first-page attempt after a failed reserved session."""
        require(book in BOOKS and day_of(datetime.now(timezone.utc)) == day)
        self.verify_clean()
        receipts = research_receipts(self.path, day)
        # Exactly one original first-page claim and no page (including an empty
        # valid result) anywhere in today's archive. No normal or second retest.
        original = f"{book}-1.json"
        require(set(receipts) == {original})
        require(not self.safe_path(ROOT / "days" / day).exists())
        require(receipts[original]["workflow_run_id"] != run)
        require(self.ordinary_usage["day"] <= day)
        used = self.ordinary_usage["calls"] if self.ordinary_usage["day"] == day else 0
        require(room(used, 1, 1 + ORDINARY_RUN))

    def reserve_retest(self, day, book, run, attempt, now):
        require(book in BOOKS and day_of(now) == day)
        require(isinstance(run, str) and re.fullmatch(r"[0-9]{1,20}", run))
        require(isinstance(attempt, str) and re.fullmatch(r"[0-9]{1,4}", attempt))
        self.preflight_retest(day, book, run)
        original = research_receipts(self.path, day)[f"{book}-1.json"]
        require(moment(original["reserved_utc"]) <= now)
        rel = ROOT / "receipts" / day / f"{book}-1-retest.json"
        self.append(rel, json_bytes({"day": day, "bookmaker": book, "page": 1, "scope": "handball",
                                     "workflow_run_id": run, "workflow_attempt": attempt, "reserved_utc": iso(now)}))
        require(research_reserved(self.path, day) == 2)

    def save(self, day, book, page, data, *, retest=False):
        require(book in BOOKS and type(page) is int and 1 <= page <= MAX_PAGES)
        require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", day))
        claims = research_receipts(self.path, day)
        original = f"{book}-{page}.json"
        retry = f"{book}-{page}-retest.json"
        require(original in claims and (retry in claims) is retest)
        rel = ROOT / "days" / day / book / f"page-{page}.json.gz"
        self.append(rel, gzip.compress(json_bytes(data), mtime=0))


def run(archive, key, pages, run_id, attempt, stats=None, *, opener=None, clock=None, pause=time.sleep, retest_book=None):
    stats = stats if stats is not None else Stats()
    stats.reason = "missing-key"
    require(bool(key))
    stats.reason = "preflight"
    require(type(pages) is int and 1 <= pages <= MAX_PAGES)
    require(retest_book is None or (retest_book in BOOKS and pages == 1))
    clock = clock or (lambda: datetime.now(timezone.utc))
    day = day_of(clock())
    if retest_book is None:
        archive.preflight(day, pages)
    else:
        archive.preflight_retest(day, retest_book, run_id)
    active = set(BOOKS) if retest_book is None else {retest_book}
    seen = {book: set() for book in BOOKS}
    total = {book: None for book in BOOKS}
    # Round-robin to sample all verified endpoints on the first page before
    # expanding. No unbounded crawl, new book, sport or date parameter.
    for page in range(1, pages + 1):
        for book in BOOKS:
            if book not in active:
                continue
            if stats.attempts:
                pause(PACE)
            now = clock()
            stats.reason = "receipt-reserve"
            stats.http_status = None
            require(day_of(now) == day and stats.attempts < MAX_DAILY)
            if retest_book is None:
                archive.reserve(day, book, page, run_id, attempt, now)
            else:
                archive.reserve_retest(day, book, run_id, attempt, now)
            require(day_of(clock()) == day)
            stats.attempts += 1
            body, sha, size, rate = fetch(book, page, key, opener, stats)
            now = clock()
            stats.reason = "shape"
            raw, total[book], more, ids = page_envelope(body, page, total[book])
            require(not seen[book].intersection(ids))  # shifting or repeated page: stop
            seen[book].update(ids)
            rows = [r for source in raw if (r := normalize(book, source, now)) is not None]
            halves = sum(r["halves"] is not None for r in rows)
            stats.reason = "receipt-save"
            evidence = {"bookmaker": book, "sport": "handball", "page": page,
                         "captured_utc": iso(now), "url": url(book, page), "source_sha256": sha, "source_bytes": size,
                         "rate_window": rate, "total_reported": total[book], "has_more": more,
                         "source_count": len(raw), "valid_finals": len(rows), "coherent_two_halves": halves,
                         "held_or_filtered_count": len(raw) - len(rows), "rows": rows}
            if retest_book is not None:
                evidence["credential_retest"] = True
                archive.save(day, book, page, evidence, retest=True)
            else:
                archive.save(day, book, page, evidence)
            stats.pages += 1
            stats.finals += len(rows)
            stats.halves += halves
            stats.held += len(raw) - halves
            if not more or not rows:  # no useful progress, preserve evidence and stop this book
                active.remove(book)
        if not active:
            break
    stats.reason = "none"
    return stats


def config(env):
    require(env.get("GITHUB_REPOSITORY") == CODE_REPO and env.get("DATA_REPO") == REPO and
            env.get("GITHUB_REF") == "refs/heads/main" and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and
            env.get("HBT_PULSE_RESEARCH") == "on" and env.get("SPORT_SPLIT_ENABLED") == "on" and
            env.get("PRO_CONFIRMED") == "true")
    pages = env.get("PAGES_PER_BOOK", "")
    require(pages in ("1", "2", "3"))
    retest = env.get("RETEST_BOOK", "none")
    replaced = env.get("RETEST_KEY_REPLACED", "false")
    require((retest == "none" and replaced == "false") or
            (retest in BOOKS and replaced == "true" and pages == "1"))
    rid, attempt = env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", "")
    require(rid.isdigit() and 1 <= len(rid) <= 20 and attempt.isdigit() and 1 <= len(attempt) <= 4)
    return int(pages), rid, attempt, None if retest == "none" else retest


def main():
    stats = Stats()
    try:
        pages, rid, attempt, retest = config(os.environ)
        # The Pulse key remains only in this Python process. Neither private git
        # subprocesses nor their logs inherit or contain it.
        key = os.environ.pop("PULSE_HBTBT", "").strip()
        stats.reason = "missing-key"
        require(bool(key))
        stats.reason = "archive-init"
        with tempfile.TemporaryDirectory(prefix="hbt-pulse-private-") as temp:
            archive = PrivateArchive(Path(temp) / "state")
            run(archive, key, pages, rid, attempt, stats, retest_book=retest)
        status = "ok"
    except Exception:
        status = "stopped"
    # Only controlled stage labels and numeric HTTP status are public.
    print(f"status={status} reason={stats.reason} http_status={stats.http_status or 'unknown'} calls={stats.attempts} pages={stats.pages} finals={stats.finals} halves={stats.halves} held={stats.held} time={iso(datetime.now(timezone.utc))}")
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
