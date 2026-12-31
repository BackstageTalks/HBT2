"""Isolated SportsAPI Pro V2 handball match-detail pilot, aggregate only."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import sport_state
from hbt_external_research import PrivateArchive, Hold, require, json_bytes, read_json

ROOT = Path("research/sap-handball")
LIVE_BRANCH = "hbt-state"
BRANCH = "sap-hb-pilot-state"
DAYS = ("2026-12-05", "2026-12-19", "2026-12-20")
BASE = "https://api.sportsapipro.com/v2/handball"
MAX_ATTEMPTS = 14  # 1 status, 3 schedule, 4 detail + 4 stats, up to 2 lineups
DAILY_LIMIT = 100
APPROVAL = "SAP HB PILOT 14 CALLS"
UTC = timezone.utc
LEAGUES = (
    ("netherlands", ("eredivisie",), "nl-eredivisie"),
    ("spain", ("división de honor plata", "division de honor plata"), "es-plata"),
    ("germany", ("bundesliga", "hbl"), "de-hbl"),
    ("denmark", ("herreligaen", "handboldligaen", "håndboldligaen"), "dk-herreligaen"),
    ("france", ("starligue", "liqui moly starligue"), "fr-starligue"),
    ("spain", ("liga asobal", "asobal"), "es-asobal"),
    ("sweden", ("handbollsligan",), "se-handbollsligan"),
)
STAT_KEYS = {
    "goals": "goals", "total shots": "shots", "shots": "shots", "shots on target": "shots_on_target",
    "shooting efficiency": "shooting_efficiency", "saves": "saves", "goalkeeper saves": "saves",
    "7m goals": "seven_m_goals", "7m penalties": "seven_m_attempts", "7 m goals": "seven_m_goals",
    "7 meter goals": "seven_m_goals", "7 meter penalties": "seven_m_attempts", "7m shots": "seven_m_attempts",
    "turnovers": "turnovers", "suspensions": "suspensions", "2 min suspensions": "suspensions",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def obj(x):
    return x if isinstance(x, dict) else {}


def native(x):
    return type(x) is int and 0 < x <= 2**53-1


def count(x):
    return type(x) is int and x >= 0


def utc(x):
    try:
        dt = datetime.fromisoformat(x.replace("Z", "+00:00"))
        require(dt.utcoffset() == timedelta(0), "invalid-reset")
        return dt
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise Hold("invalid-reset") from None


def fetch(key, path):
    require(path == "/status" or path in {"/api/schedule/"+day+"?timezoneName=UTC" for day in DAYS}
            or re.fullmatch(r"/api/match/[1-9][0-9]{0,15}(?:/(?:statistics|lineups))?", path),
            "denied-route")
    req = Request(BASE + path, headers={"x-api-key": key, "Accept": "application/json",
                                       "User-Agent": "BlinQ-Research-Pilot/1.0"})
    try:
        try:
            resp = build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=30)
        except HTTPError as exc:
            if exc.code != 404:
                raise Hold("http-"+str(exc.code) if exc.code in (401,403,429) else "http-error") from None
            resp = exc
        with resp:
            code = resp.code
            require(code in (200, 404), "http-error")
            headers = {k.lower(): v for k,v in resp.headers.items()}
            if code == 404:
                return None, headers
            raw = resp.read(16_000_001)
            require(len(raw) <= 16_000_000, "oversize-response")
            value = read_json(raw)
            require(isinstance(value, dict) and value.get("success") is not False, "invalid-response")
            return value, headers
    except (URLError, OSError, UnicodeError):
        raise Hold("network-error") from None


def status(payload, now):
    require(obj(payload).get("success") is True
            and str(obj(obj(payload).get("account")).get("plan")).strip().casefold()=="free", "not-free")
    usage = obj(payload.get("usage"))
    used, left, limit = (usage.get(k) for k in ("requests_today", "remaining", "daily_limit"))
    require(count(used) and count(left) and type(limit) is int and limit == DAILY_LIMIT
            and used + left == limit and left >= MAX_ATTEMPTS, "quota-unverified")
    reset = utc(usage.get("reset_at"))
    require(600 < (reset-now).total_seconds() <= 86400 and reset == (now+timedelta(days=1)).replace(hour=0,minute=0,second=0,microsecond=0),
            "reset-unverified")
    return left, reset


def header_quota(headers, prior, reset, first):
    limit, left, reset_at = (headers.get("x-ratelimit-"+k) for k in ("limit","remaining","reset"))
    require(limit == "100" and isinstance(left, str) and re.fullmatch(r"[0-9]{1,3}", left),
            "quota-headers-unverified")
    left = int(left)
    require(0 <= left < prior and prior-left in ((1,2) if first else (1,))
            and utc(reset_at)==reset, "quota-delta-unverified")
    return left


def league(event):
    tour = obj(event.get("tournament"))
    unique = obj(tour.get("uniqueTournament"))
    names = {str(x).strip().casefold() for x in (unique.get("name"),tour.get("name")) if isinstance(x,str)}
    cats = {str(x).strip().casefold() for x in (obj(unique.get("category")).get("name"),obj(tour.get("category")).get("name"))
            if isinstance(x,str)}
    sports = [obj(obj(x.get("category")).get("sport")).get("slug") for x in (tour,unique)]
    if any(v is not None and v!="handball" for v in sports):
        return None
    matches = [tag for country,aliases,tag in LEAGUES if country in cats and names.intersection(aliases)]
    return matches[0] if len(matches)==1 else None


def signature(event, day):
    event = obj(event)
    ids = (event.get("id"),obj(obj(event.get("tournament")).get("uniqueTournament")).get("id"),
           obj(event.get("homeTeam")).get("id"),obj(event.get("awayTeam")).get("id"))
    ts = event.get("startTimestamp")
    s = obj(event.get("status"))
    scores = (obj(event.get("homeScore")), obj(event.get("awayScore")))
    final = tuple(x.get("current") for x in scores)
    if not (all(native(v) for v in ids) and ids[2]!=ids[3] and native(ts)
            and s.get("type")=="finished" and s.get("code")==100
            and all(count(v) and v<=120 for v in final) and sum(final)>=30):
        return None
    if any(x.get("overtime") not in (None,0) or x.get("period3") not in (None,0)
           or x.get("period4") not in (None,0) or x.get("penalties") not in (None,0) for x in scores):
        return None
    for score in scores:
        halves=(score.get("period1"),score.get("period2"))
        if all(count(x) for x in halves) and sum(halves)!=score["current"]:
            return None
    try:
        if datetime.fromtimestamp(ts,UTC).date().isoformat()!=day:
            return None
    except (ValueError,OSError,OverflowError):
        return None
    tag=league(event)
    return (tag, ids, ts, final) if tag else None


def select(schedules, report):
    candidates = {}
    seen = set()
    duplicates = set()
    for day, payload in schedules:
        if payload is None or not isinstance(payload.get("events"),list):
            raise Hold("schedule-shape")
        events=payload["events"]
        report["schedule_rows"] += len(events)
        if payload.get("partial") is True or payload.get("hasMore") is True or (
                count(payload.get("totalPages")) and payload["totalPages"]>1) or payload.get("nextPage"):
            report["partial_schedule_days"] += 1
        for e in events:
            if isinstance(e,dict) and native(e.get("id")):
                if e["id"] in seen:
                    duplicates.add(e["id"])
                seen.add(e["id"])
            sig=signature(e,day)
            if sig:
                candidates[sig[1][0]]=(day,sig)
    report["duplicate_schedule_ids"] = len(duplicates)
    valid = [v for k,v in candidates.items() if k not in duplicates]
    report["native_final_candidates"]=len(valid)
    selected=[]
    for _,_,tag in LEAGUES:
        pool=[v for v in valid if v[1][0]==tag]
        if pool:
            selected.append(min(pool,key=lambda v:(-v[1][2],v[1][1][0])))
    return selected[:4]


def detail_event(body):
    body=obj(body)
    return obj(body.get("event")) or body


def response_matches(body, ids):
    """If the native route also supplies identity facts, refuse contradictions."""
    body=obj(body)
    for field in ("eventId","matchId"):
        if field in body and body[field]!=ids[0]:
            return False
    embedded=obj(body.get("event"))
    if "id" in embedded and embedded["id"]!=ids[0]:
        return False
    for side, expected in (("homeTeam",ids[2]),("awayTeam",ids[3])):
        for container in (body,embedded):
            team=obj(container.get(side))
            if "id" in team and team["id"]!=expected:
                return False
    return True


def stats(body, final):
    stats = obj(body).get("statistics")
    if not isinstance(stats,list) or not stats:
        return "missing",set()
    facts={}
    conflicts=set()
    for period in stats:
        if obj(period).get("period")!="ALL":
            continue
        for g in obj(period).get("groups",[]) if isinstance(obj(period).get("groups"),list) else []:
            entries=obj(g).get("statisticsItems")
            for item in entries if isinstance(entries,list) else []:
                item=obj(item)
                name=item.get("name")
                label=STAT_KEYS.get(" ".join(name.casefold().split())) if isinstance(name,str) else None
                if label is None:
                    continue
                pair=tuple(item.get(k) for k in ("homeValue","awayValue"))
                good=all(type(v) in (int,float) and math.isfinite(v) and 0<=v<=300 for v in pair)
                if label=="shooting_efficiency":
                    good=good and all(v<=100 for v in pair)
                else:
                    good=good and all(type(v) is int for v in pair)
                if not good:
                    continue
                if label in facts and facts[label]!=pair:
                    conflicts.add(label)
                facts[label]=pair
    if "goals" in facts and facts["goals"]!=final:
        return "conflicting-final",set()
    if conflicts:
        return "conflicting-stat",set()
    if "shots" in facts and any(s<g for s,g in zip(facts["shots"],final)):
        return "inconsistent-shots",set()
    if "seven_m_goals" in facts and "seven_m_attempts" in facts and any(
            g>a for g,a in zip(facts["seven_m_goals"],facts["seven_m_attempts"])):
        return "inconsistent-seven-m",set()
    return ("recognized" if facts else "unrecognized"),set(facts)


def lineup(body):
    value=obj(body)
    sides=[]
    for side in ("home","away"):
        players=obj(value.get(side)).get("players")
        if not isinstance(players,list) or not players:
            return False
        ids=[obj(obj(p).get("player")).get("id") for p in players]
        if not all(native(i) for i in ids) or len(set(ids))!=len(ids):
            return False
        sides.append(set(ids))
    return not sides[0].intersection(sides[1])


class Archive(PrivateArchive):
    """Dedicated, provisioned private branch; live state is provenance only."""
    def __init__(self,path):
        repo,token=sport_state.credentials()
        require(repo=="BackstageTalks/hbt","wrong-private-repo")
        sport_state.verify_private(repo,token)
        self.repo,self.token=repo,token
        self.path=Path(path)
        self.remote=f"https://github.com/{repo}.git"
        self.path.mkdir()
        sport_state.git(self.path,"init","-q")
        sport_state.git(self.path,"config","core.hooksPath","/dev/null")
        sport_state.git(self.path,"remote","add","origin",self.remote)
        expected=self.remote_sha()
        self.live_sha=self.ref_sha(LIVE_BRANCH)
        sport_state.git(self.path,"fetch","--depth=1","--no-tags","origin",f"refs/heads/{BRANCH}",authenticated=True)
        require(sport_state.git(self.path,"rev-parse","FETCH_HEAD").decode().strip()==expected,"state-advanced")
        sport_state.git(self.path,"checkout","-q","-b",BRANCH,"FETCH_HEAD")
        self.verify_clean()

    def ref_sha(self,branch):
        require(branch in (BRANCH,LIVE_BRANCH),"invalid-branch")
        value=sport_state.api("repos/"+self.repo+"/git/ref/heads/"+branch,self.token)["object"]["sha"]
        require(isinstance(value,str) and re.fullmatch(r"[a-f0-9]{40}",value),"state-invalid")
        return value

    def remote_sha(self):
        return self.ref_sha(BRANCH)

    def verify_clean(self):
        require(sport_state.git(self.path,"remote","get-url","origin").decode().strip()==self.remote and
                sport_state.git(self.path,"branch","--show-current").decode().strip()==BRANCH and
                not sport_state.git(self.path,"status","--porcelain","--untracked-files=all") and
                self.head()==self.remote_sha(),"state-advanced")
        # A dedicated empty seed + append-only research files only. Reject a
        # mistaken branch cloned from actual HDB data.
        paths=sport_state.git(self.path,"ls-tree","-r","--name-only","HEAD").decode().splitlines()
        require(all(p=="README.md" or re.fullmatch(r"research/sap-handball/(?:pilot-v1\.json|(?:claims|receipts)/\d{4}-\d{2}-\d{2}\.json)",p) for p in paths),"unexpected-state-files")

    def safe_path(self, rel):
        require(rel.is_relative_to(ROOT) and not any(p in {"",".",".."} for p in rel.parts),"invalid-path")
        target=self.path
        for part in rel.parts:
            target=target/part
            require(not target.is_symlink(),"symlink-refused")
        return target

    def append(self, files):
        self.verify_clean()
        require(bool(files),"invalid-path")
        for rel in files:
            require(re.fullmatch(r"research/sap-handball/(?:pilot-v1\.json|(?:claims|receipts)/\d{4}-\d{2}-\d{2}\.json)",str(rel))
                    and not self.safe_path(rel).exists(),"already-claimed")
        for rel,data in files.items():
            path=self.safe_path(rel);path.parent.mkdir(parents=True,exist_ok=True)
            with path.open("xb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
        expected={str(p) for p in files}
        sport_state.git(self.path,"add","--",*sorted(expected))
        staged=sport_state.git(self.path,"diff","--cached","--name-status","-z").split(b"\0")
        require(staged[-1:]==[b""] and len(staged[:-1])==2*len(expected) and
                all(x==b"A" for x in staged[:-1:2]) and {x.decode() for x in staged[1:-1:2]}==expected,"unexpected-state-files")
        sport_state.git(self.path,"-c","user.name=BlinQ research","-c","user.email=candidate@users.noreply.github.com",
                        "commit","-qm","Append isolated private HB SAP pilot proof")
        sport_state.git(self.path,"push","-q","origin",f"HEAD:refs/heads/{BRANCH}",authenticated=True)
        require(self.remote_sha()==self.head(),"private-readback-mismatch")
        for rel,data in files.items():
            require(sport_state.git(self.path,"show","HEAD:"+str(rel))==data,"private-readback-mismatch")

    def claim(self, day, run_id):
        record=json_bytes({"day":day,"run":run_id,"max_attempts":MAX_ATTEMPTS,"hard_daily_cap":DAILY_LIMIT,"pinned_live_state_sha":self.live_sha})
        self.append({ROOT/"pilot-v1.json":record, ROOT/"claims"/(day+".json"):record})
        return record

    def verify_claim(self, day, record):
        # Only a competing pilot writer can advance this dedicated branch.
        # Never fetch/rebase/retry or contact the provider on a stale snapshot.
        self.verify_clean()
        for rel in (ROOT/"pilot-v1.json",ROOT/"claims"/(day+".json")):
            require(sport_state.git(self.path,"show","HEAD:"+str(rel))==record,"claim-not-committed")
        require(self.remote_sha()==self.head(),"state-advanced")

    def save_receipt(self, day, record, report):
        self.verify_claim(day,record)
        self.append({ROOT/"receipts"/(day+".json"):json_bytes(report)})


def checkout_revision():
    try:
        sha = subprocess.check_output(["git","rev-parse","HEAD"],stderr=subprocess.DEVNULL,
                                      text=True,timeout=10).strip()
        require(not subprocess.check_output(["git","status","--porcelain","--untracked-files=all"],
                                              stderr=subprocess.DEVNULL,text=True,timeout=10),
                "checkout-dirty")
        return sha
    except (OSError,subprocess.SubprocessError):
        raise Hold("checkout-revision-unverified") from None


def run(archive_factory, env=None, request=fetch, clock=lambda:datetime.now(UTC), revision=checkout_revision):
    env=os.environ if env is None else env
    report=Counter()
    report.update({"attempts":0,"schedule_rows":0,"partial_schedule_days":0})
    counts=Counter()
    league_counts={}
    claim=archive=None
    try:
        require(env.get("GITHUB_REPOSITORY")=="BackstageTalks/HBT2" and env.get("GITHUB_REF")=="refs/heads/main"
                and env.get("GITHUB_EVENT_NAME")=="workflow_dispatch" and env.get("GITHUB_RUN_ATTEMPT")=="1"
                and env.get("SPORT_SPLIT_ENABLED")=="on" and env.get("HBT_SAP_PILOT_ENABLED")=="on"
                and env.get("HBT_SAP_APPROVAL")==APPROVAL and env.get("HBT_SAP_FREE_CONFIRMED")=="true",
                "not-approved")
        approved=env.get("HBT_SAP_APPROVED_SHA")
        require(isinstance(approved,str) and re.fullmatch(r"[a-f0-9]{40}",approved)
                and approved==env.get("GITHUB_SHA") and approved==revision(),"approved-sha-mismatch")
        key=env.get("SAP_HBTBT")
        require(isinstance(key,str) and bool(key) and key==key.strip() and not any(ord(c)<32 for c in key),"missing-secret")
        run_id=env.get("GITHUB_RUN_ID","")
        require(re.fullmatch(r"[0-9]{1,20}",run_id),"run-id-missing")
        now=clock()
        day=now.date().isoformat()
        require(all(d<day for d in DAYS) and now.hour*60+now.minute<1430,"unsafe-date-or-reset")
        archive=archive_factory()
        # The account proof itself is metered. Reserve all possible attempts first.
        claim=archive.claim(day,run_id)
        archive.verify_claim(day,claim)
        contact_now=clock()
        require(contact_now.date().isoformat()==day and contact_now.hour*60+contact_now.minute<1430,
                "unsafe-date-or-reset")
        report["attempts"]+=1
        payload,_=request(key,"/status")
        remaining, reset=status(payload,clock())
        report["remaining_after_status_reported"]=remaining
        report["free_plan_verified"]=1

        def get(path):
            nonlocal remaining
            require(report["attempts"]<MAX_ATTEMPTS and remaining>0 and clock().date().isoformat()==day
                    and reset-clock()>timedelta(seconds=45),"hard-stop")
            archive.verify_claim(day,claim)
            require(clock().date().isoformat()==day and reset-clock()>timedelta(seconds=45),"hard-stop")
            report["attempts"]+=1
            body,headers=request(key,path)
            remaining=header_quota(headers,remaining,reset,report["attempts"]==2)
            report["remaining_after_last_metered"]=remaining
            return body

        schedules=[(d,get("/api/schedule/"+d+"?timezoneName=UTC")) for d in DAYS]
        selected=select(schedules,report)
        report["selected"]=len(selected)
        lineups=0
        for d,sig in selected:
            tag,ids,_,final=sig
            lc=league_counts.setdefault(tag,Counter())
            lc["selected"]+=1
            route="/api/match/"+str(ids[0])
            event=detail_event(get(route))
            if signature(event,d)!=sig:
                report["identity_held"]+=1
                lc["identity_held"]+=1
                continue
            report["detail_verified"]+=1
            lc["detail_verified"]+=1
            body=get(route+"/statistics")
            label,facts=stats(body,final) if response_matches(body,ids) else ("response-identity-held",set())
            counts[label]+=1
            lc[label]+=1
            for field in sorted(facts):
                counts[field]+=1
                lc[field]+=1
            if lineups<2:
                lineups+=1
                lineups_body=get(route+"/lineups")
                if response_matches(lineups_body,ids) and lineup(lineups_body):
                    counts["lineups_both_native"]+=1
                    lc["lineups_both_native"]+=1
                else:
                    counts["lineups_missing_or_unproven"]+=1
        outcome="COMPLETE_AGGREGATE_ONLY"
        reason=None
    except Hold as exc:
        outcome="STOPPED"
        # Hold messages originate from fixed guards in this module/dependencies.
        reason=str(exc) if re.fullmatch(r"[a-z0-9-]{1,70}",str(exc)) else "withheld"
    except Exception:
        outcome="STOPPED"
        reason="unexpected-internal-error"
    result={"outcome":outcome,"reason":reason,"counts":dict(report),"stat_counts":dict(counts),
            "league_counts":{k:dict(v) for k,v in league_counts.items()}}
    if claim is not None:
        try:
            archive.save_receipt(day,claim,result)
        except Exception:
            return {"outcome":"STOPPED","reason":"receipt-not-confirmed","prior_stop_reason":reason,
                    "counts":{"attempts":report["attempts"]}}
    return result


def main():
    with tempfile.TemporaryDirectory() as directory:
        result=run(lambda:Archive(Path(directory)/"private"))
    print(json.dumps(result,sort_keys=True))
    return 0 if result["outcome"]=="COMPLETE_AGGREGATE_ONLY" else 1


if __name__=="__main__":
    sys.exit(main())
