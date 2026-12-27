"""Sportradar Handball v2: one-shot, internal trial evaluation only.

No canonical joins, production calls, archive of provider rows, model changes, or
public statistics. An immutable private receipt precedes the one physical call.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request

import sport_state

CODE_REPO = "BackstageTalks/HBT2"
DATA_REPO = "BackstageTalks/hbt"
ROOT = Path("research/sportradar-handball")
CLAIM = ROOT / "pilot.claim.json"
RECEIPT = ROOT / "pilot.receipt.json"
LIMIT = 200
MAX_BYTES = 8_000_000
HOST = "https://api.sportradar.com/handball/trial/v2/en/schedules"


class Hold(ValueError):
    """Fixed, safe reason code; never use provider error content."""


def require(ok, reason="schema"):
    if not ok:
        raise Hold(reason)


def utcnow():
    return datetime.now(timezone.utc)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       allow_nan=False, separators=(",", ":")) + "\n").encode()


def unique_pairs(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def no_constant(_):
    raise Hold("schema")


def decode(raw):
    try:
        require(isinstance(raw, bytes) and len(raw) <= MAX_BYTES, "response-size")
        return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=no_constant)
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        if isinstance(exc, Hold):
            raise
        raise Hold("schema") from None


def day(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Hold("date") from None


def timestamp(value):
    require(isinstance(value, str) and len(value) <= 64)
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(value.utcoffset() is not None)
    return value.astimezone(timezone.utc)


def ident(value, kind):
    require(isinstance(value, str) and re.fullmatch(r"sr:" + kind + r":[1-9]\d{0,15}", value))
    return value


def text(value):
    require(isinstance(value, str) and bool(value.strip()) and len(value) <= 300
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value))
    return value


def score(value):
    require(type(value) is int and 0 <= value <= 199)
    return value


def normal_halves(periods, ft):
    """Only exactly two identified regular halves with arithmetic proof."""
    try:
        require(isinstance(periods, list) and len(periods) == 2)
        by_number = {}
        for p in periods:
            n = p["number"]
            require(type(n) is int and n in (1, 2) and n not in by_number)
            allowed = ("regular_period", "1st_half" if n == 1 else "2nd_half")
            require(p["type"] in allowed)
            by_number[n] = (score(p["home_score"]), score(p["away_score"]))
        h1, h2 = by_number[1], by_number[2]
        require(tuple(a + b for a, b in zip(h1, h2)) == ft and sum(h1) > 0 and sum(h2) > 0)
        return (h1, h2)
    except (Hold, TypeError, ValueError, KeyError, AttributeError):
        return None


def normalize(row, requested, now):
    """Return a strictly unlinked, memory-only final candidate or None."""
    try:
        event, status = row["sport_event"], row["sport_event_status"]
        provider_id = ident(event["id"], "sport_event")
        context = event["sport_event_context"]
        require(context["sport"].get("id") == "sr:sport:6" and context["sport"].get("name") == "Handball")
        comp = context["competition"]
        competition_id = ident(comp["id"], "competition")
        competition_name = text(comp["name"])
        start = timestamp(event["start_time"])
        require(event.get("start_time_confirmed") is True and start.date() == requested and start < now)
        require(not event.get("replaced_by") and not event.get("resume_time"))
        competitors = event["competitors"]
        require(isinstance(competitors, list) and len(competitors) == 2)
        teams = {}
        for item in competitors:
            side = item["qualifier"]
            require(side in ("home", "away") and side not in teams and item.get("virtual", False) is False)
            teams[side] = (ident(item["id"], "competitor"), text(item["name"]))
        require(set(teams) == {"home", "away"} and teams["home"][0] != teams["away"][0])
        require(status["status"] == "closed" and status["match_status"] == "ended")
        for flag in ("decided_by_fed", "count_abandoned"):
            require(status.get(flag, False) is False)
        ft = (score(status["home_score"]), score(status["away_score"]))
        require(sum(ft) > 0)
        # Exclude extra-time/penalty evidence from regular-time evaluation.
        for key in ("home_overtime_score", "away_overtime_score"):
            require(key not in status)
        for key, val in zip(("home_normaltime_score", "away_normaltime_score"), ft):
            if key in status:
                require(score(status[key]) == val)
        if "match_tie" in status:
            require(type(status["match_tie"]) is bool and status["match_tie"] == (ft[0] == ft[1]))
        winner = status.get("winner_id")
        if winner is not None:
            require(ft[0] != ft[1] and winner == teams["home" if ft[0] > ft[1] else "away"][0])
        periods = status.get("period_scores")
        if isinstance(periods, list):
            require(all(isinstance(p, dict) and p.get("type") in ("regular_period", "1st_half", "2nd_half") for p in periods))
        halves = normal_halves(periods, ft)
        return {"source": "sportradar", "sport": "handball", "provider_event_id": provider_id,
                "competition_id": competition_id, "competition_name": competition_name,
                "home_id": teams["home"][0], "home": teams["home"][1],
                "away_id": teams["away"][0], "away": teams["away"][1],
                "start_utc": start.isoformat(), "final_home": ft[0], "final_away": ft[1],
                "halves": halves, "canonical_event_id": None}
    except (Hold, TypeError, KeyError, ValueError, OverflowError, AttributeError):
        return None


def evaluate(raw, requested, now):
    """Return aggregate counters only; discard all provider rows in this pilot."""
    body = decode(raw)
    require(isinstance(body, dict) and isinstance(body.get("summaries"), list))
    rows = body["summaries"]
    require(len(rows) <= LIMIT)
    seen = set()
    finals = halves = 0
    for row in rows:
        try:
            event_id = ident(row["sport_event"]["id"], "sport_event")
        except (Hold, KeyError, TypeError):
            raise Hold("schema") from None
        require(event_id not in seen, "duplicate-event")
        seen.add(event_id)
        candidate = normalize(row, requested, now)
        if candidate is not None:
            finals += 1
            halves += int(candidate["halves"] is not None)
    return {"source_count": len(rows), "valid_finals": finals, "coherent_halves": halves,
            "held": len(rows) - finals, "page_may_be_incomplete": len(rows) == LIMIT}


@dataclass(frozen=True)
class Plan:
    target: date
    run: str
    attempt: str


def plan(env, now):
    required = {
        "GITHUB_REPOSITORY": CODE_REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "DATA_REPO": DATA_REPO,
        "SPORT_SPLIT_ENABLED": "on",
        "HBT_SRAD_RESEARCH": "on",
        "HBT_SRAD_TRIAL_CONFIRMED": "true",
        "HBT_SRAD_INTERNAL_ONLY": "true",
        "HBT_SRAD_HEADROOM_CONFIRMED": "true",
    }
    require(all(env.get(k) == v for k, v in required.items()), "config")
    target = day(env.get("HBT_SRAD_DATE"))
    require(now.date() - timedelta(days=30) <= target < now.date(), "date")
    run, attempt = env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", "")
    require(re.fullmatch(r"[1-9]\d{0,19}", run) and attempt == "1", "run")
    return Plan(target, run, attempt)


def selected_key(env):
    key = env.pop("SRAD", "")
    require(isinstance(key, str) and 1 <= len(key) <= 512 and key == key.strip()
            and all(33 <= ord(c) <= 126 for c in key), "missing-key")
    return key


def fetch(target, key, *, opener=None):
    """Fixed trial endpoint, no redirects/proxies/retries; provider body never logged."""
    url = f"{HOST}/{target.isoformat()}/summaries.json?start=0&limit={LIMIT}"
    request = Request(url, method="GET", headers={"accept": "application/json",
                      "accept-encoding": "identity", "x-api-key": key})
    opener = opener or build_opener(ProxyHandler({}), sport_state.NoRedirect())
    try:
        with opener.open(request, timeout=30) as reply:
            require(reply.geturl() == url and reply.status == 200, "response")
            require(reply.headers.get_content_type() == "application/json", "response")
            require(reply.headers.get("Content-Encoding", "identity").lower() == "identity", "response")
            raw = reply.read(MAX_BYTES + 1)
            require(len(raw) <= MAX_BYTES, "response-size")
            return raw
    except HTTPError as exc:
        code = exc.code
        raise Hold({401:"credential-rejected", 403:"access-refused", 402:"payment-refused",
                    429:"quota-refused"}.get(code, "http-error")) from None
    except (URLError, TimeoutError, OSError):
        raise Hold("transport") from None


class PrivateEvidence:
    """Append-only exact two paths on private HBT state, nonforce CAS/readback."""
    def __init__(self, path):
        repo, token = sport_state.credentials()
        require(repo == DATA_REPO, "private-repo")
        sport_state.verify_private(repo, token)
        self.repo, self.token = repo, token
        self.path = Path(path)
        self.path.mkdir()
        self.remote = f"https://github.com/{repo}.git"
        self.ref = "refs/heads/" + sport_state.BRANCH
        self.git("init", "-q")
        self.git("config", "core.hooksPath", "/dev/null")
        self.git("remote", "add", "origin", self.remote)
        expected = self.remote_sha()
        self.git("fetch", "--depth=1", "--no-tags", "origin", self.ref, authenticated=True)
        require(self.git("rev-parse", "FETCH_HEAD").decode().strip() == expected, "state-drift")
        self.git("checkout", "-q", "-b", sport_state.BRANCH, "FETCH_HEAD")
        self.clean()

    def git(self, *args, **kwargs):
        return sport_state.git(self.path, *args, **kwargs)

    def remote_sha(self):
        ref = sport_state.api("repos/" + self.repo + "/git/ref/heads/" + sport_state.BRANCH,
                             self.token)["object"]["sha"]
        require(isinstance(ref, str) and re.fullmatch(r"[a-f0-9]{40}", ref), "state-drift")
        return ref

    def head(self):
        rev = self.git("rev-parse", "HEAD").decode().strip()
        require(re.fullmatch(r"[a-f0-9]{40}", rev), "state-drift")
        return rev

    def clean(self):
        require(not self.git("status", "--porcelain", "--untracked-files=all") and
                self.git("remote", "get-url", "origin").decode().strip() == self.remote and
                self.git("branch", "--show-current").decode().strip() == sport_state.BRANCH and
                self.head() == self.remote_sha(), "state-drift")

    def safe_path(self, rel):
        require(rel in (CLAIM, RECEIPT), "private-path")
        target = self.path
        for part in rel.parts:
            target = target / part
            require(not target.is_symlink(), "private-path")
        return target

    def append(self, rel, raw):
        self.clean()
        target = self.safe_path(rel)
        require(not target.exists(), "already-claimed")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        self.git("add", "--", rel.as_posix())
        require(self.git("diff", "--cached", "--name-status").decode().splitlines() ==
                ["A\t" + rel.as_posix()], "private-path")
        self.git("-c", "user.name=BlinQ research", "-c", "user.email=candidate@users.noreply.github.com",
                 "commit", "-qm", "Append private SRAD trial audit")
        revision = self.head()
        self.git("push", "-q", "origin", "HEAD:" + self.ref, authenticated=True)
        require(self.remote_sha() == revision and self.git("show", f"HEAD:{rel.as_posix()}") == raw,
                "private-readback")

    def reserve(self, p, now):
        require(not self.safe_path(CLAIM).exists() and not self.safe_path(RECEIPT).exists(),
                "already-claimed")
        raw = json_bytes({"schema": 1, "sport": "handball", "purpose": "internal-trial-evaluation",
                          "date": p.target.isoformat(), "run": p.run, "attempt": p.attempt,
                          "owner_confirmed_positive_free_headroom": True, "reserved_utc": now.isoformat(),
                          "max_requests": 1})
        self.append(CLAIM, raw)
        return raw

    def finish(self, claim, outcome, stats, now):
        require(self.safe_path(CLAIM).read_bytes() == claim, "private-readback")
        require(outcome in ("ok", "credential-rejected", "access-refused", "payment-refused",
                           "quota-refused", "http-error", "transport", "response",
                           "response-size", "schema", "duplicate-event", "unexpected"), "receipt")
        require((outcome == "ok") == (stats is not None), "receipt")
        require(stats is None or (set(stats) == {"source_count", "valid_finals", "coherent_halves",
                                               "held", "page_may_be_incomplete"} and
                all(type(stats[k]) is int for k in ("source_count", "valid_finals", "coherent_halves", "held")) and
                0 <= stats["coherent_halves"] <= stats["valid_finals"] <= stats["source_count"] <= LIMIT and
                stats["held"] == stats["source_count"] - stats["valid_finals"] and
                stats["page_may_be_incomplete"] is (stats["source_count"] == LIMIT)), "receipt")
        import hashlib
        self.append(RECEIPT, json_bytes({"schema": 1, "claim_sha256": hashlib.sha256(claim).hexdigest(),
                                        "observed_utc": now.isoformat(), "outcome": outcome,
                                        "attempted": True, "aggregate_evaluation": stats}))


def run(p, key, evidence, *, getter=fetch, clock=utcnow):
    # A successful reservation/readback is mandatory before the sole request.
    require(bool(key), "missing-key")
    claim = evidence.reserve(p, clock())
    result = None
    outcome = "unexpected"
    try:
        result = evaluate(getter(p.target, key), p.target, clock())
        outcome = "ok"
    except Hold as exc:
        outcome = str(exc)
    except Exception:
        outcome = "unexpected"
    evidence.finish(claim, outcome, result, clock())
    return outcome == "ok"


def main():
    # Only overall transport status and time are emitted to the public runner.
    # No provider body, event IDs, quota numbers, coverage or exception text.
    try:
        p = plan(os.environ, utcnow())
        key = selected_key(os.environ)
        with tempfile.TemporaryDirectory(prefix="srad-private-") as tmp:
            ok = run(p, key, PrivateEvidence(Path(tmp) / "state"))
    except Exception:
        ok = False
    print("status=" + ("ok" if ok else "hold") + " time=" + utcnow().isoformat())
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
