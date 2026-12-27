"""Manual, one-date HBT-only research: API-Sports and Broadage.

No canonical HDB, daily, settlement, model, board or published output writes.
Only sanitized quota proof and immutable *private* research evidence.
"""
from dataclasses import dataclass
from datetime import datetime, date, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, ProxyHandler, Request

import sport_state

CODE_REPO = "BackstageTalks/HBT2"
DATA_REPO = "BackstageTalks/hbt"
ROOT = Path("research/external-handball")
SOURCES = {"apisports", "broadage"}
API_HOST = "https://v1.handball.api-sports.io"
BROADAGE_PATH = "/handball/match/list/results"
MAX_BYTES = 16_000_000
MAX_ROWS = 10000
BRANCH = "hbt-state"
UTC = timezone.utc


class Hold(ValueError):
    """Fixed local reason; no raw provider body or exception text."""


def require(ok, reason="invalid-shape"):
    if not ok:
        raise Hold(reason)


def uint(v, bound=2**53-1):
    require(type(v) is int and 0 <= v <= bound)
    return v


def identity(v):
    require(uint(v) > 0, "invalid-identity")
    return str(v)


def clean_name(v):
    require(isinstance(v, str) and 0 < len(v.strip()) <= 300 and not any(ord(c) < 32 for c in v), "invalid-identity")
    return v.strip()


def day(v):
    require(isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v), "invalid-date")
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise Hold("invalid-date") from None


def moment(v):
    require(isinstance(v, str) and len(v) <= 64, "invalid-time")
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise Hold("invalid-time") from None
    require(t.utcoffset() == timedelta(0), "invalid-time")
    return t.astimezone(UTC)


def unique_pairs(items):
    result = {}
    for k, v in items:
        require(k not in result, "duplicate-json-key")
        result[k] = v
    return result


def read_json(raw):
    def reject(_):
        raise Hold("invalid-json")
    try:
        return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=reject)
    except (ValueError, UnicodeError) as e:
        if isinstance(e, Hold):
            raise
        raise Hold("invalid-json") from None


def json_bytes(v):
    return (json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def broadage_base(value):
    """Dashboard-supplied host, only within Broadage's own HTTPS namespace."""
    require(isinstance(value, str) and 0 < len(value) <= 200, "broadage-host-unverified")
    try:
        u = urlsplit(value)
        valid = (u.scheme == "https" and u.hostname and
                 u.netloc == u.hostname and
                 re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+broadage\.com", u.hostname) and
                 u.hostname not in {"www.broadage.com", "account.broadage.com", "developers.broadage.com"} and
                 not u.query and not u.fragment and
                 re.fullmatch(r"(?:/[A-Za-z0-9_-]+){0,3}/?", u.path))
    except ValueError:
        valid = False
    require(valid, "broadage-host-unverified")
    return value.rstrip("/")


@dataclass(frozen=True)
class Spec:
    source: str
    mode: str
    target: str
    run: str
    host: str = ""
    broadage_tournament: str = ""
    broadage_remaining: int = 0
    broadage_verified: str = ""
    broadage_trial_end: str = ""


def config(env, now):
    require(env.get("GITHUB_REPOSITORY") == CODE_REPO and env.get("GITHUB_REF") == "refs/heads/main" and
            env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and env.get("GITHUB_RUN_ATTEMPT") == "1" and
            env.get("SPORT_SPLIT_ENABLED") == "on" and env.get("HBT_EXT_RESEARCH") == "on", "wrong-runtime")
    source, mode = env.get("HBT_EXT_SOURCE"), env.get("HBT_EXT_MODE")
    require(source in SOURCES and mode in {"proof", "harvest"}, "select-source-mode")
    require(env.get("HDB_KEY_CONFIRMED") == "true", "assigned-key-required")
    run = env.get("GITHUB_RUN_ID", "")
    require(re.fullmatch(r"[1-9][0-9]{0,19}", run), "wrong-runtime")
    target = env.get("HBT_EXT_DATE", "")
    if mode == "proof":
        require(not target, "proof-no-date")
        # Broadage documents no quota-free account endpoint. Never guess.
        require(source == "apisports", "broadage-dashboard-proof-required")
        return Spec(source, mode, "", run)
    # The owner must verify free inclusion and actual contractual rights to retain normalized private research evidence.
    require(env.get("DATA_REPO") == DATA_REPO and env.get("FREE_INCLUDED_CONFIRMED") == "true", "free-private-evaluation-attestation-required")
    requested = day(target)
    require(date(2012, 1, 1) <= requested < now.date(), "past-date-only")
    if source == "apisports":
        return Spec(source, mode, target, run)
    require(1 <= (now.date() - requested).days <= 7, "broadage-seven-day-window")
    require(env.get("BROADAGE_SPANISH_TRIAL_CONFIRMED") == "true", "broadage-trial-unverified")
    verified = moment(env.get("BROADAGE_VERIFIED_UTC"))
    trial_end = moment(env.get("BROADAGE_TRIAL_END_UTC"))
    require(timedelta(0) <= now - verified <= timedelta(minutes=10) and
            now < trial_end <= now + timedelta(days=31), "broadage-trial-unverified")
    tid = env.get("BROADAGE_TOURNAMENT_ID", "")
    remaining = env.get("BROADAGE_REMAINING", "")
    require(re.fullmatch(r"[1-9][0-9]{0,9}", tid) and
            re.fullmatch(r"[1-9][0-9]{0,4}", remaining) and 1 <= int(remaining) <= 28800,
            "broadage-trial-unverified")
    return Spec(source, mode, target, run, broadage_base(env.get("BROADAGE_API_BASE")), tid, int(remaining),
                verified.isoformat(), trial_end.isoformat())


@dataclass
class Stats:
    stage: str = "config"
    http_status: int | None = None
    calls: int = 0
    proof_calls: int = 0
    finalized: int = 0
    halves: int = 0
    held: int = 0
    remaining: int | None = None
    remaining_kind: str = "unknown"


class Transport:
    """Fixed GET routes, selected key only, no redirects/proxies/retries."""
    def __init__(self, spec, key, opener=None):
        require(isinstance(key, str) and bool(key) and key == key.strip(), "missing-key")
        self.spec, self.key = spec, key
        self.opener = opener or build_opener(ProxyHandler({}), sport_state.NoRedirect())

    def __call__(self, route, stats):
        s = self.spec
        if s.source == "apisports":
            require(route in {"status", "results"}, "invalid-route")
            target = API_HOST + ("/status" if route == "status" else "/games?" + urlencode({"date":s.target,"timezone":"UTC"}))
            headers = {"x-apisports-key":self.key}
        else:
            require(s.source == "broadage" and route == "results", "invalid-route")
            target = broadage_base(s.host) + BROADAGE_PATH + "?" + urlencode({"date":day(s.target).strftime("%d/%m/%Y")})
            headers = {"Ocp-Apim-Subscription-Key":self.key,"languageId":"2","Accept":"application/json"}
        stats.http_status = None
        stats.stage = "transport"
        try:
            with self.opener.open(Request(target, headers=headers, method="GET"), timeout=60) as reply:
                if type(reply.status) is int and 100 <= reply.status <= 599:
                    stats.http_status = reply.status
                require(reply.status == 200 and reply.geturl() == target, "http-or-redirect")
                stats.stage = "body"
                require(reply.headers.get("Content-Type","").split(";")[0].strip().lower() == "application/json", "unexpected-content")
                raw = reply.read(MAX_BYTES + 1)
                require(len(raw) <= MAX_BYTES, "response-too-large")
                return read_json(raw), raw, reply.headers
        except HTTPError as exc:
            if type(exc.code) is int and 100 <= exc.code <= 599:
                stats.http_status = exc.code
            raise Hold("http-error") from None
        except (URLError, TimeoutError, OSError):
            raise Hold("transport-error") from None


def header_int(headers, name):
    v = headers.get_all(name)
    require(isinstance(v, list) and len(v) == 1 and isinstance(v[0], str) and re.fullmatch(r"[0-9]{1,6}", v[0]), "quota-header-unverified")
    return int(v[0])


def api_headers(headers):
    cap = header_int(headers, "x-ratelimit-requests-limit")
    left = header_int(headers, "x-ratelimit-requests-remaining")
    minute = header_int(headers, "X-RateLimit-Limit")
    minute_left = header_int(headers, "X-RateLimit-Remaining")
    require(cap == 100 and 0 <= left <= cap and 0 < minute <= 1000 and 0 <= minute_left <= minute, "quota-header-unverified")
    return left, minute_left


def api_free_proof(body, headers):
    require(isinstance(body, dict) and body.get("get") == "status" and body.get("errors") in ([], {}) and
            body.get("parameters") in ([], {}) and type(body.get("results")) is int and body["results"] == 1, "quota-schema-unverified")
    try:
        sub, requests = body["response"]["subscription"], body["response"]["requests"]
        require(sub["plan"] == "Free" and sub["active"] is True, "not-active-free-plan")
        require(uint(requests["limit_day"]) == 100, "not-active-free-plan")
        current = uint(requests["current"], 100)
    except (KeyError, TypeError):
        raise Hold("quota-schema-unverified") from None
    left, minute_left = api_headers(headers)
    require(left == 100-current and left >= 2 and minute_left >= 1, "insufficient-or-inconsistent-headroom")
    # Account names, email, subscription dates and raw status body are not saved.
    return left


def api_rows(body, target):
    require(isinstance(body, dict) and set(body) <= {"get","parameters","errors","results","response","paging"} and
            body.get("get") == "games" and body.get("errors") in ([], {}) and
            body.get("parameters") == {"date":target, "timezone":"UTC"}, "unexpected-games-envelope")
    rows = body.get("response")
    require(isinstance(rows,list) and uint(body.get("results"),MAX_ROWS) == len(rows), "unexpected-games-envelope")
    if "paging" in body:
        require(body["paging"] == {"current":1,"total":1}, "incomplete-page")
    return rows


def pair(obj):
    require(isinstance(obj,dict), "invalid-score")
    return tuple(uint(obj.get(k),199) for k in ("home","away"))


def halves_or_none(first, second, final):
    # Missing/inconsistent period values must not be reconstructed from total.
    try:
        a,b = pair(first), pair(second)
        require(tuple(a[i]+b[i] for i in range(2)) == final and sum(a)>0 and sum(b)>0, "inconsistent-halves")
        return {"home_h1":a[0],"away_h1":a[1],"home_h2":b[0],"away_h2":b[1]}
    except Hold:
        return None


def api_match(row, target):
    require(isinstance(row,dict))
    start = moment(row.get("date"))
    require(start.date().isoformat() == target and row.get("timezone") == "UTC" and
            uint(row.get("timestamp")) == int(start.timestamp()) and row.get("time") == start.strftime("%H:%M"), "ambiguous-kickoff")
    status = row.get("status",{})
    require(isinstance(status,dict) and status.get("short") == "FT" and status.get("long") == "Finished", "not-regulation-final")
    try:
        league, teams = row["league"], row["teams"]
        home, away = teams["home"], teams["away"]
        ids = identity(home["id"]), identity(away["id"])
        names = clean_name(home["name"]), clean_name(away["name"])
        require(ids[0] != ids[1] and names[0] != names[1], "invalid-identity")
        season = uint(league["season"],9999)
        require(2012 <= season <= start.year, "invalid-identity")
        league_id, league_name = identity(league["id"]), clean_name(league["name"])
        final = pair(row["scores"])
        require(sum(final)>0, "invalid-score")
    except (KeyError,TypeError):
        raise Hold("invalid-identity") from None
    periods = row.get("periods")
    halves = halves_or_none(periods.get("first"),periods.get("second"),final) if isinstance(periods,dict) else None
    result = {"source":"apisports","sport":"handball","provider_event_id":identity(row.get("id")),
              "league_id":league_id,"league":league_name,"season":season,"start_utc":start.isoformat(),
              "home_id":ids[0],"away_id":ids[1],"home":names[0],"away":names[1],
              "final_home":final[0],"final_away":final[1],"halves":halves,
              "halves_source":"provider-periods" if halves else None,
              "quality":"provider-final-coherent-halves-unlinked" if halves else "provider-final-halves-held-unlinked",
              "canonical_event_id":None}
    country = row.get("country")
    if isinstance(country,dict) and isinstance(country.get("name"),str):
        result["country"] = clean_name(country["name"])
    return result


def broadage_match(row, spec):
    require(isinstance(row,dict))
    try:
        start=datetime.strptime(row["date"],"%d/%m/%Y %H:%M:%S").replace(tzinfo=UTC)
        require(start.strftime("%d/%m/%Y %H:%M:%S")==row["date"] and start.date().isoformat()==spec.target, "ambiguous-kickoff")
        t=row["tournament"]
        require(identity(t["id"]) == spec.broadage_tournament, "outside-confirmed-trial")
        league=clean_name(t["name"])
        require((re.search(r"\bASOBAL\b",league,re.I) is not None or
                 (re.search(r"\b(?:Spanish|Spain)\b",league,re.I) is not None and
                  re.search(r"\b(?:1st|first)\b",league,re.I) is not None)) and
                re.search(r"\b(?:women|female|femenina|junior|youth|cup|copa|2nd|second|3rd|third)\b",league,re.I) is None, "outside-confirmed-trial")
        status=row["status"]
        require(type(status.get("id")) is int and status["id"]==5 and status.get("shortName")=="FT" and status.get("name")=="Full Time", "not-regulation-final")
        home,away=row["homeTeam"],row["awayTeam"]
        ids=identity(home["id"]),identity(away["id"])
        names=clean_name(home["name"]),clean_name(away["name"])
        require(ids[0]!=ids[1] and names[0]!=names[1],"invalid-identity")
        scores=home["score"],away["score"]
        final=tuple(uint(v["regular"],199) for v in scores)
        require(sum(final)>0 and tuple(uint(v["current"],199) for v in scores)==final and
                not any(v.get(k) not in (0,None) for v in scores for k in ("extraTime","penalties")), "invalid-score")
        stage=identity(row["stage"]["id"])
    except (KeyError,TypeError,AttributeError,ValueError) as e:
        if isinstance(e,Hold):
            raise
        raise Hold("invalid-identity") from None
    # Broadage provides cumulative half-time + regulation final. Derived H2 is
    # marked as a difference, never presented as a directly supplied period.
    halves=None
    try:
        ht=tuple(uint(v["halfTime"],199) for v in scores)
        h2=tuple(final[i]-ht[i] for i in range(2))
        require(all(v>=0 for v in h2) and sum(ht)>0 and sum(h2)>0,"inconsistent-halves")
        halves=halves_or_none(dict(zip(("home","away"),ht)),dict(zip(("home","away"),h2)),final)
    except (KeyError,Hold):
        pass
    return {"source":"broadage","sport":"handball","provider_event_id":identity(row.get("id")),
            "league_id":spec.broadage_tournament,"league":league,"stage_id":stage,"start_utc":start.isoformat(),
            "home_id":ids[0],"away_id":ids[1],"home":names[0],"away":names[1],
            "final_home":final[0],"final_away":final[1],"halves":halves,
            "halves_source":"derived-regular-minus-provider-halftime" if halves else None,
            "quality":"provider-final-coherent-halves-unlinked" if halves else "provider-final-halves-held-unlinked",
            "canonical_event_id":None}


def normalize(spec, body):
    rows = api_rows(body,spec.target) if spec.source=="apisports" else body
    require(isinstance(rows,list) and len(rows)<=MAX_ROWS,"invalid-results-list")
    # Broadage trial scope is whole-response strict, not a guessed league filter.
    if spec.source=="broadage":
        for row in rows:
            require(isinstance(row,dict) and isinstance(row.get("tournament"),dict) and
                    identity(row["tournament"].get("id"))==spec.broadage_tournament,"outside-confirmed-trial")
    ids={}
    duplicates=set()
    for row in rows:
        try:
            eid=identity(row.get("id") if isinstance(row,dict) else None)
        except Hold:
            continue
        if eid in ids: duplicates.add(eid)
        ids[eid]=True
    good=[]
    for row in rows:
        try:
            eid=identity(row.get("id") if isinstance(row,dict) else None)
            if eid in duplicates: continue
            good.append(api_match(row,spec.target) if spec.source=="apisports" else broadage_match(row,spec))
        except Hold as exc:
            if spec.source=="broadage" and str(exc)=="outside-confirmed-trial":
                raise
            continue
    fixtures={}
    ambiguous=set()
    for item in good:
        key=(item["league_id"],item["start_utc"],tuple(sorted((item["home_id"],item["away_id"]))))
        if key in fixtures:
            ambiguous.add(key)
        fixtures[key]=item
    accepted=[v for k,v in fixtures.items() if k not in ambiguous]
    return accepted,len(rows)-len(accepted)


def paths(spec, consumption_day):
    day(spec.target)
    day(consumption_day)
    require(spec.source in SOURCES,"invalid-path")
    base=ROOT/spec.source
    return (base/"claims"/(spec.target+".json"),
            base/"run-days"/(consumption_day+".json"),
            base/"receipts"/(spec.target+".json"),
            base/"days"/(spec.target+".json.gz"))


class PrivateArchive:
    """Append-only exact HBT branch; private git, no force push or retry."""
    def __init__(self,path):
        repo,token=sport_state.credentials()
        require(repo==DATA_REPO,"wrong-private-repo")
        sport_state.verify_private(repo,token)
        self.repo,self.token=repo,token
        self.path=Path(path)
        self.remote=f"https://github.com/{repo}.git"
        self.path.mkdir()
        sport_state.git(self.path,"init","-q")
        sport_state.git(self.path,"config","core.hooksPath","/dev/null")
        sport_state.git(self.path,"remote","add","origin",self.remote)
        expected=self.remote_sha()
        sport_state.git(self.path,"fetch","--depth=1","--no-tags","origin",f"refs/heads/{BRANCH}",authenticated=True)
        require(sport_state.git(self.path,"rev-parse","FETCH_HEAD").decode().strip()==expected,"state-advanced")
        sport_state.git(self.path,"checkout","-q","-b",BRANCH,"FETCH_HEAD")
        self.verify_clean()

    def head(self):
        value=sport_state.git(self.path,"rev-parse","HEAD").decode().strip()
        require(re.fullmatch(r"[a-f0-9]{40}",value),"state-invalid")
        return value

    def remote_sha(self):
        value=sport_state.api("repos/"+self.repo+"/git/ref/heads/"+BRANCH,self.token)["object"]["sha"]
        require(isinstance(value,str) and re.fullmatch(r"[a-f0-9]{40}",value),"state-invalid")
        return value

    def safe_path(self, rel):
        require(rel.is_relative_to(ROOT) and not any(p in {"",".",".."} for p in rel.parts),"invalid-path")
        target=self.path
        for part in rel.parts:
            target=target/part
            require(not target.is_symlink(),"symlink-refused")
        return target

    def verify_clean(self):
        require(sport_state.git(self.path,"remote","get-url","origin").decode().strip()==self.remote and
                sport_state.git(self.path,"branch","--show-current").decode().strip()==BRANCH and
                not sport_state.git(self.path,"status","--porcelain","--untracked-files=all") and
                self.head()==self.remote_sha(),"state-advanced")

    def append(self, files):
        self.verify_clean()
        require(bool(files),"invalid-path")
        for rel in files:
            require(re.fullmatch(r"research/external-handball/(?:broadage|apisports)/(?:claims|run-days|receipts|days)/\d{4}-\d{2}-\d{2}\.json(?:\.gz)?",str(rel)) and
                    not self.safe_path(rel).exists(),"already-claimed")
        for rel,data in files.items():
            p=self.safe_path(rel);p.parent.mkdir(parents=True,exist_ok=True)
            with p.open("xb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
        expected={str(p) for p in files}
        sport_state.git(self.path,"add","--",*sorted(expected))
        staged=sport_state.git(self.path,"diff","--cached","--name-status","-z").split(b"\0")
        require(staged[-1:]==[b""] and len(staged[:-1])==2*len(expected) and
                all(x==b"A" for x in staged[:-1:2]) and {x.decode() for x in staged[1:-1:2]}==expected,"unexpected-state-files")
        sport_state.git(self.path,"-c","user.name=BlinQ research","-c","user.email=candidate@users.noreply.github.com","commit","-qm","Append private external HBT research evidence")
        sport_state.git(self.path,"push","-q","origin",f"HEAD:refs/heads/{BRANCH}",authenticated=True)
        require(self.remote_sha()==self.head(),"private-readback-mismatch")
        for rel,data in files.items():
            require(sport_state.git(self.path,"show","HEAD:"+str(rel))==data,"private-readback-mismatch")

    def reserve(self,spec,now,remaining):
        claim,marker,receipt,payload=paths(spec,now.date().isoformat())
        self.verify_clean()
        require(not any(self.safe_path(x).exists() for x in (claim,marker,receipt,payload)),"already-claimed")
        record={"schema":1,"scope":"handball","source":spec.source,"target":spec.target,"run":spec.run,
                "consumption_day":now.date().isoformat(),"max_data_requests":1,"remaining_before":remaining}
        if spec.source=="broadage":
            record.update(trial_tournament_id=spec.broadage_tournament,trial_verified_utc=spec.broadage_verified,
                          trial_end_utc=spec.broadage_trial_end)
        raw=json_bytes(record)
        self.append({claim:raw,marker:raw})
        return record

    def save(self,spec,record,receipt,payload=None):
        claim,marker,receipt_path,payload_path=paths(spec,record["consumption_day"])
        raw=json_bytes(record)
        require(sport_state.git(self.path,"show","HEAD:"+str(claim))==raw and
                sport_state.git(self.path,"show","HEAD:"+str(marker))==raw,"missing-committed-claim")
        require(isinstance(receipt,dict) and
                all(receipt.get(k)==record[k] for k in ("source","scope","target","run","consumption_day")) and
                type(receipt.get("schema")) is int and receipt["schema"]==1 and
                type(receipt.get("attempted")) is bool and receipt.get("status") in {"ok","no-usable","hold"},
                "invalid-receipt")
        if payload is None:
            require(receipt["status"]=="hold" and "sha256" not in receipt,"invalid-receipt")
        else:
            require(receipt["attempted"] and receipt["status"] in {"ok","no-usable"} and
                    receipt.get("sha256")==hashlib.sha256(payload).hexdigest(),"invalid-receipt")
        files={receipt_path:json_bytes(receipt)}
        if payload is not None:
            files[payload_path]=payload
        self.append(files)


def run(spec,get,archive,stats,clock=lambda:datetime.now(UTC)):
    proof_at=None
    if spec.source=="apisports":
        stats.stage="quota-proof"
        stats.proof_calls+=1
        status,status_raw,headers=get("status",stats)
        stats.stage="quota-proof"
        stats.remaining=api_free_proof(status,headers)
        stats.remaining_kind="remote-before"
        proof_at=clock()
        del status,status_raw
        if spec.mode=="proof":
            stats.stage="none"
            return "ok"
    else:
        stats.remaining=spec.broadage_remaining
        stats.remaining_kind="dashboard-before"
    stats.http_status=None  # proof HTTP status is not a data-request status
    require(spec.mode=="harvest" and archive is not None,"harvest-state-required")
    now=clock()
    stats.stage="reserve"
    # No data request before exact durable private claim + per-source/day cap.
    record=archive.reserve(spec,now,stats.remaining)
    receipt={"schema":1,"source":spec.source,"scope":"handball","target":spec.target,"run":spec.run,
             "consumption_day":record["consumption_day"],"attempted":False,"status":"hold"}
    payload=None
    try:
        before=clock()
        require(before.date()==now.date(),"utc-day-changed")
        if spec.source=="broadage":
            require(timedelta(0) <= before-moment(spec.broadage_verified) <= timedelta(minutes=10) and
                    before < moment(spec.broadage_trial_end),"broadage-trial-unverified")
        else:
            require(proof_at is not None and timedelta(0)<=before-proof_at<=timedelta(seconds=60),"quota-proof-stale")
        stats.calls+=1
        receipt["attempted"]=True
        body,raw,headers=get("results",stats)
        if spec.source=="apisports":
            stats.stage="quota-after"
            left,_=api_headers(headers)
            require(left==stats.remaining-1,"quota-delta-unverified")
            stats.remaining=left
            stats.remaining_kind="remote-after"
        stats.stage="normalize"
        accepted,held=normalize(spec,body)
        receipt.update(status="ok" if accepted else "no-usable",finals=len(accepted),
                       halves=sum(row["halves"] is not None for row in accepted),held=held)
        # Only factual normalized rows, source digest/size and counts; do not
        # persist arbitrary response fields (or any status/account payload).
        packet={"schema":1,"source":spec.source,"target":spec.target,"source_sha256":hashlib.sha256(raw).hexdigest(),
                "source_bytes":len(raw),"captured_utc":clock().isoformat(),"held":held,"normalized":accepted}
        expanded=json_bytes(packet)
        require(len(expanded)<=MAX_BYTES*2,"archive-too-large")
        payload=gzip.compress(expanded,mtime=0)
        receipt["sha256"]=hashlib.sha256(payload).hexdigest()
    except Exception as exc:
        # Receipt retains only safe local stage/status; never raw provider error.
        receipt={"schema":1,"source":spec.source,"scope":"handball","target":spec.target,"run":spec.run,
                 "consumption_day":record["consumption_day"],"attempted":receipt["attempted"],"status":"hold","reason":stats.stage}
        payload=None
        if isinstance(exc,Hold) and re.fullmatch(r"[a-z0-9-]{1,60}",str(exc)):
            receipt["reason"]=str(exc)
    receipt["http_status"]=stats.http_status
    if spec.source=="apisports" and stats.remaining is not None:
        receipt["remaining_observed"]=stats.remaining
        receipt["remaining_kind"]=stats.remaining_kind
    stats.stage="receipt-save"
    archive.save(spec,record,receipt,payload)
    # Counts describe durably saved evidence only, not a failed/partial write.
    stats.finalized=receipt.get("finals",0)
    stats.halves=receipt.get("halves",0)
    stats.held=receipt.get("held",0)
    stats.stage="none" if receipt["status"]=="ok" else receipt.get("reason","no-usable")
    return receipt["status"]


def main():
    stats=Stats()
    status="hold"
    try:
        now=datetime.now(UTC)
        spec=config(os.environ,now)
        # Selected provider key is removed before private Git subprocesses.
        key=os.environ.pop("HBT_EXT_SELECTED_KEY",None)
        stats.stage="missing-key"
        require(bool(key),"missing-key")
        get=Transport(spec,key)
        if spec.mode=="proof":
            status=run(spec,get,None,stats)
        else:
            stats.stage="archive-init"
            with tempfile.TemporaryDirectory(prefix="hbt-ext-private-") as tmp:
                archive=PrivateArchive(Path(tmp)/"state")
                # Revalidate fresh dashboard attestation before live execution.
                require(config(os.environ,datetime.now(UTC))==spec,"config-changed")
                status=run(spec,get,archive,stats)
    except Exception as exc:
        if isinstance(exc,Hold) and re.fullmatch(r"[a-z0-9-]{1,60}",str(exc)):
            stats.stage=str(exc)
    print(f"status={status} reason={stats.stage} http_status={stats.http_status or 'unknown'} "
          f"data_calls={stats.calls} proof_calls={stats.proof_calls} finals={stats.finalized} halves={stats.halves} "
          f"held={stats.held} remaining={stats.remaining if stats.remaining is not None else 'unknown'} remaining_kind={stats.remaining_kind}")
    return 0 if status=="ok" else 1


if __name__=="__main__":
    raise SystemExit(main())
