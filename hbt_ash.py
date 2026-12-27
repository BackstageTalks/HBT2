"""Opt-in, bounded free-credit handball research. Never update live/model files."""
import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, Request

from sport_state import NoRedirect

BASE = "https://api.api.sh"
ACCOUNT = "/v1/account"
MATCHES = "/sofascore/v1/matches"
MAX_CREDITS = 3
MAX_BYTES = 32 * 1024 * 1024
STATE = Path("state")
ARCHIVE = Path("research/api-sh-handball")
CODE_REPO = "BackstageTalks/HBT2"


class Hold(Exception):
    """Fixed, non-sensitive status code; never propagate provider body."""


def now_utc():
    return datetime.now(timezone.utc)


def uint(value):
    if type(value) is not int or value < 0:
        raise Hold("unknown-number")
    return value


def iso_utc(value):
    if not isinstance(value, str):
        raise Hold("unknown-time")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Hold("unknown-time") from None
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0):
        raise Hold("unknown-time")
    return dt


def exact_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise Hold("invalid-date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Hold("invalid-date") from None


@dataclass(frozen=True)
class Spec:
    mode: str
    days: tuple
    scope: str
    scope_id: str
    run: str
    attested: bool

    @property
    def key(self):
        return "top20" if not self.scope_id else self.scope + "-" + self.scope_id

    def params(self, day):
        params = {"date": day, "utc_offset": "0", "raw": "1"}
        # The documented sport parameter applies only to most-followed mode;
        # scoped responses are checked event-by-event for handball identity.
        if self.scope_id:
            params[self.scope + "_id"] = self.scope_id
        else:
            params.update(sport="handball", top="20")
        return params

    def path(self, day, suffix):
        if day not in self.days or suffix not in ("claim.json", "receipt.json", "json.gz"):
            raise Hold("invalid-archive-path")
        if not re.fullmatch(r"(?:top20|(?:category|tournament)-[1-9][0-9]{0,9})", self.key):
            raise Hold("invalid-archive-path")
        exact_date(day)
        return ARCHIVE / self.key / (day + "." + suffix)


KEY_SLOTS = frozenset(("ASH_T", "ASH_M"))
SELECTED_KEY_ENV = "HBT_ASH_SELECTED_KEY"


def validate_key_slot(env):
    # The manual selector is independent of date/scope claims. A different
    # slot must never create a new reservation namespace.
    if env.get("HBT_ASH_KEY_SLOT") not in KEY_SLOTS:
        raise Hold("select-one-key")


def selected_key(env):
    """Accept only the single workflow-selected value; never read fallback keys."""
    validate_key_slot(env)
    value = env.get(SELECTED_KEY_ENV)
    if not isinstance(value, str) or not value or value.strip() != value:
        raise Hold("missing-selected-key")
    return value


def spec_from_env(env, now):
    if (env.get("GITHUB_REPOSITORY") != CODE_REPO or
        env.get("GITHUB_REF") != "refs/heads/main" or
        env.get("GITHUB_EVENT_NAME") != "workflow_dispatch" or
        env.get("GITHUB_RUN_ATTEMPT") != "1" or
        not re.fullmatch(r"[1-9][0-9]{0,19}", env.get("GITHUB_RUN_ID", ""))):
        raise Hold("wrong-runtime")
    validate_key_slot(env)
    mode = env.get("HBT_ASH_MODE", "")
    start, end = env.get("HBT_ASH_FROM", ""), env.get("HBT_ASH_TO", "")
    cat, tour = env.get("HBT_ASH_CATEGORY", ""), env.get("HBT_ASH_TOURNAMENT", "")
    attested = env.get("HBT_ASH_FREE_CONFIRMED") == "true"
    if mode == "proof":
        if start or end or cat or tour:
            raise Hold("proof-no-queries")
        return Spec(mode, (), "", "", env["GITHUB_RUN_ID"], False)
    if mode != "harvest" or not attested:
        raise Hold("owner-free-attestation-required")
    if (cat and tour) or any(x and not re.fullmatch(r"[1-9][0-9]{0,9}", x) for x in (cat, tour)):
        raise Hold("invalid-scope")
    first, last = exact_date(start), exact_date(end)
    count = (last - first).days + 1
    if not 1 <= count <= MAX_CREDITS or last >= now.date():
        raise Hold("invalid-past-day-range")
    days = tuple(str(first + timedelta(days=i)) for i in range(count))
    return Spec(mode, days, "category" if cat else "tournament" if tour else "", cat or tour,
                env["GITHUB_RUN_ID"], attested)


@dataclass(frozen=True)
class Proof:
    free: int
    daily: int
    monthly: int


def free_proof(body, now, required):
    """Validate the documented /v1/account example, not a generic balance."""
    try:
        if body["success"] is not True:
            raise Hold("account-refused")
        acc, credits, spend = body["account"], body["credits"], body["spend"]
        if acc["status"] != "active" or acc["unlimited"] is not False:
            raise Hold("account-not-free")
        if body["plan"] is not None or uint(credits["plan"]) or uint(credits["payg"]):
            raise Hold("account-not-free")
        free = uint(credits["free"])
        if uint(credits["total"]) != free or free > 1000:
            raise Hold("account-not-free")
        reset = iso_utc(credits["free_resets_at"])
        if not now + timedelta(minutes=5) < reset <= now + timedelta(days=32):
            raise Hold("reset-not-proven")
        if spend["period"] != "UTC":
            raise Hold("cap-not-proven")
        # Hard team caps, not just local counters. Refuse missing/null/large caps.
        dc, mc = uint(spend["daily_limit"]), uint(spend["monthly_limit"])
        if not (0 < dc <= 1000 and 0 < mc <= 1000):
            raise Hold("cap-not-proven")
        today, month = uint(spend["today"]), uint(spend["this_month"])
        if today > month:
            raise Hold("spend-not-proven")
        proof = Proof(free, dc - today, mc - month)
        # Within the current free bucket AND both remote caps.
        # Only free-only accounts are accepted; owner must separately confirm
        # auto top-up disabled (documented account schema does not expose it).
        if min(proof.free, proof.daily, proof.monthly) < required:
            raise Hold("insufficient-free-headroom")
        return proof
    except (KeyError, TypeError, AttributeError):
        raise Hold("account-schema-unknown") from None


class Transport:
    """Fixed HTTPS host and endpoint paths, no redirects and no retries."""
    def __init__(self, key):
        if not isinstance(key, str) or not key or key.strip() != key:
            raise Hold("missing-key")
        self.key = key
        self.opener = build_opener(NoRedirect())

    def __call__(self, path, params=None):
        if path not in (ACCOUNT, MATCHES):
            raise Hold("invalid-route")
        url = BASE + path + ("?" + urlencode(params) if params else "")
        req = Request(url, headers={"x-api-key": self.key, "Accept": "application/json"},
                      method="GET")
        try:
            with self.opener.open(req, timeout=120) as reply:
                if reply.status != 200:
                    raise Hold("provider-refused")
                data = reply.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise Hold("response-too-large")
                def reject_constant(_):
                    raise ValueError("nonfinite")
                body = json.loads(data, parse_constant=reject_constant)
                headers = {k.lower(): v for k, v in reply.headers.items()}
        except HTTPError as exc:
            code = exc.code
            raise Hold("http-" + str(code) if code in (400, 401, 402, 403, 404, 429, 502, 503) else "http-error") from None
        except (URLError, TimeoutError, OSError):
            raise Hold("transport-error") from None
        except (ValueError, UnicodeError):
            raise Hold("invalid-response") from None
        if not isinstance(body, dict):
            raise Hold("invalid-response")
        return body, headers


def header_uint(headers, name):
    v = headers.get(name, "")
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]{1,10}", v):
        raise Hold("missing-credit-telemetry")
    return int(v)


def account(get, now, required):
    body, headers = get(ACCOUNT)
    # Free endpoint may omit price headers; if present, must be zero.
    if "x-credits-used" in headers and header_uint(headers, "x-credits-used") != 0:
        raise Hold("account-not-free")
    if "credits_used" in body and uint(body["credits_used"]) != 0:
        raise Hold("account-not-free")
    return free_proof(body, now, required)


def validate_response(body, headers, spec, day, proof):
    # Current provider schema and exact consumed credits, no silent drift.
    if body.get("success") is False:
        raise Hold("provider-refused")
    if (uint(body.get("credits_used")) != 1 or header_uint(headers, "x-credits-used") != 1
        or header_uint(headers, "x-credits-remaining") != proof.free - 1):
        raise Hold("charge-or-balance-mismatch")
    if body.get("date") != day or type(body.get("utc_offset")) is not int or body["utc_offset"] != 0:
        raise Hold("wrong-date")
    req = headers.get("x-request-id")
    if not isinstance(req, str) or not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", req):
        raise Hold("missing-request-id")
    events = body.get("events")
    if not isinstance(events, list) or uint(body.get("count")) != len(events):
        raise Hold("incomplete-event-list")
    if spec.scope_id:
        if str(body.get(spec.scope + "_id")) != spec.scope_id:
            raise Hold("wrong-scope")
    elif body.get("category_id") is not None or body.get("tournament_id") is not None:
        raise Hold("wrong-scope")
    ids = set()
    finals = halves = 0
    for event in events:
        if not isinstance(event, dict) or event.get("sport") != "handball":
            raise Hold("unexpected-sport")
        eid = uint(event.get("id"))
        if not eid or eid in ids or iso_utc(event.get("start_time")).date().isoformat() != day:
            raise Hold("ambiguous-event")
        ids.add(eid)
        if spec.scope_id:
            scope = event.get(spec.scope)
            if not isinstance(scope, dict) or str(scope.get("id")) != spec.scope_id:
                raise Hold("wrong-scope")
        if event.get("status") != "finished":
            continue
        try:
            h, a = uint(event["home_score"]), uint(event["away_score"])
            ht = event["home_team"]["id"]
            at = event["away_team"]["id"]
            if not uint(ht) or not uint(at) or ht == at:
                raise Hold("invalid-identity")
        except (KeyError, TypeError, Hold):
            continue
        finals += 1
        # SofaScore raw period fields are evidence only, not canonical writes.
        raw = event.get("raw")
        if isinstance(raw, dict):
            try:
                hs, ass = raw["homeScore"], raw["awayScore"]
                h1, a1 = uint(hs["period1"]), uint(ass["period1"])
                h2, a2 = uint(hs["period2"]), uint(ass["period2"])
                if h1 + h2 == h and a1 + a2 == a:
                    halves += 1
            except (KeyError, TypeError, Hold):
                pass
    return req, len(events), finals, halves


def file_path(root, relative):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise Hold("unexpected-state-dir")
    path = root
    for piece in relative.parts:
        path = path / piece
        if path.is_symlink():
            raise Hold("symlink-refused")
    return path


def write_once(root, relative, data):
    path = file_path(root, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    # No overwrite; interrupted writes are held for manual review.
    with path.open("xb") as f:
        f.write(data)
    return path


def json_bytes(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def claim_body(spec, day):
    return {"schema": 1, "scope": spec.key, "day": day,
            "run": spec.run, "max_credits": 1, "params": spec.params(day)}


def git(root, *args):
    """No provider/data credentials or inherited tracing in local Git reads."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(["git", "-C", str(root), *args], env=env, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def verify_claim(root, spec, day):
    path = spec.path(day, "claim.json")
    data = file_path(root, path).read_bytes()
    if data != json_bytes(claim_body(spec, day)):
        raise Hold("missing-current-reservation")
    # Claim must already be in the committed private checkout, not just on disk.
    if git(root, "show", "HEAD:" + str(path)) != data:
        raise Hold("uncommitted-reservation")


def collect(root, spec, get, clock=now_utc):
    if spec.mode != "harvest" or not spec.attested:
        raise Hold("owner-free-attestation-required")
    for day in spec.days:
        verify_claim(root, spec, day)
        if any(file_path(root, spec.path(day, suffix)).exists()
               for suffix in ("receipt.json", "json.gz")):
            raise Hold("already-attempted")
    attempted = archived = finals = halves = 0
    previous_proof = None
    for i, day in enumerate(spec.days):
        receipt = {"schema": 1, "scope": spec.key, "day": day, "run": spec.run,
                   "attempted": False, "status": "hold", "time": clock().isoformat()}
        try:
            # Fresh remote proof before every metered request; accounts may be shared.
            proof = account(get, clock(), len(spec.days) - i)
            # Refuse concurrent account traffic, credit replenishment, cap changes
            # or a UTC spend reset between metered requests.
            if previous_proof is not None and proof != Proof(
                previous_proof.free - 1, previous_proof.daily - 1,
                previous_proof.monthly - 1,
            ):
                raise Hold("account-balance-changed")
            previous_proof = proof
            receipt["attempted"] = True
            attempted += 1
            body, headers = get(MATCHES, spec.params(day))
            req, count, nfinal, nhalf = validate_response(body, headers, spec, day, proof)
            expanded = json_bytes(body)
            if len(expanded) > MAX_BYTES:
                raise Hold("response-too-large")
        except Hold as exc:
            receipt["reason"] = str(exc)
            write_once(root, spec.path(day, "receipt.json"), json_bytes(receipt))
            return 2, attempted, archived, finals, halves
        data = gzip.compress(expanded, mtime=0)
        receipt.update(status="ok" if nfinal and nhalf else "no-usable",
                       charged=1, request_id=req, count=count, finals=nfinal, halves=nhalf,
                       sha256=hashlib.sha256(data).hexdigest())
        write_once(root, spec.path(day, "json.gz"), data)
        write_once(root, spec.path(day, "receipt.json"), json_bytes(receipt))
        archived += 1
        finals += nfinal
        halves += nhalf
        if receipt["status"] != "ok":
            return 2, attempted, archived, finals, halves
    return 0, attempted, archived, finals, halves


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("plan", "quota", "collect"))
    args = parser.parse_args()
    try:
        spec = spec_from_env(os.environ, now_utc())
        if args.command == "plan":
            print(f"status=ok requested_days={len(spec.days)} time={now_utc().isoformat()}")
            return 0
        key = selected_key(os.environ)
        os.environ.pop(SELECTED_KEY_ENV, None)
        get = Transport(key)
        if args.command == "quota":
            p = account(get, now_utc(), len(spec.days) or 1)
            print(f"status=ok free={p.free} daily_headroom={p.daily} monthly_headroom={p.monthly} time={now_utc().isoformat()}")
            return 0
        code, attempted, saved, finals, halves = collect(STATE, spec, get)
        print(f"status={'ok' if code == 0 else 'hold'} attempted={attempted} archived={saved} finals={finals} halves={halves} time={now_utc().isoformat()}")
        return code
    except Hold as exc:
        # Only locally defined fixed status labels originate in Hold.
        reason = str(exc)
        if not re.fullmatch(r"[a-z0-9-]{1,60}", reason):
            reason = "unknown"
        print("status=hold reason=" + reason + " time=" + now_utc().isoformat())
        return 2 if args.command == "collect" else 1
    except Exception:
        print("status=failed time=" + now_utc().isoformat())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
