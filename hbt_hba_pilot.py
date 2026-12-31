"""One manually gated, read-only HBA pilot. No production state mutation."""
import csv
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request

BASE = "https://api.handballapi.com"
CAP = 6
COUNTRIES = ("no", "se", "dk", "fr")
APPROVAL = "HBA FREE PILOT 6 CALLS"
ID = re.compile(r"^(mt|tm|cp)_[a-z0-9]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")

class Stop(Exception):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def now_utc():
    return datetime.now(timezone.utc)

def instant(value):
    if not isinstance(value, str):
        raise ValueError("date")
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("offset")
    return d.astimezone(timezone.utc)

def intnorm(v):
    return type(v) is int and v >= 0

def source_id(v, prefix):
    return isinstance(v, str) and v.startswith(prefix+"_") and bool(ID.fullmatch(v))

def usage(body, now, remaining=CAP):
    d = body.get("data") if isinstance(body, dict) else None
    if not isinstance(d, dict) or d.get("plan") != "free" or d.get("per_day") != 50 or d.get("per_minute") != 10 or d.get("all_endpoints") is not False:
        raise Stop("free_plan_not_verified")
    used = d.get("calls_today")
    if not intnorm(used) or used + remaining > 50:
        raise Stop("insufficient_free_quota")
    if d.get("results_from") != (now.date()-timedelta(days=1)).isoformat():
        raise Stop("date_scope_not_verified")
    try:
        reset = instant(d.get("resets_at"))
    except (ValueError,TypeError):
        raise Stop("reset_not_verified")
    if reset != datetime.combine(now.date()+timedelta(days=1), datetime.min.time(), timezone.utc) or (reset-now).total_seconds() < 90:
        raise Stop("reset_window")
    return used

def transport(key, path, params):
    # Fixed endpoint set; never send token to user-controlled URLs or redirects.
    if path not in ("/v1/usage", "/v1/results/yesterday", "/v1/meta/completeness"):
        raise Stop("path")
    url = BASE + path + ("?" + urlencode(params) if params else "")
    request = Request(url, headers={"Authorization":"Bearer "+key, "Accept":"application/json", "User-Agent":"BlinQ-HBA-Research/1.0"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as res:
            if res.status != 200: raise Stop("http_non_200")
            raw = res.read(2_000_001)
            if len(raw)>2_000_000: raise Stop("response_too_large")
            return json.loads(raw)
    except HTTPError as e:
        raise Stop("http_"+str(e.code)) from None
    except (URLError, OSError, ValueError):
        raise Stop("transport_or_json") from None

def norm(value):
    if not isinstance(value,str):
        return ""
    return " ".join("".join(c for c in unicodedata.normalize("NFKD",value.casefold()) if not unicodedata.combining(c)).split())

def parse_score(s):
    if isinstance(s,str) and re.fullmatch(r"[0-9]{1,3}-[0-9]{1,3}",s):
        return tuple(map(int,s.split("-")))
    return None

def feed_index(folder):
    index = defaultdict(list)
    paths=sorted(folder.glob("*-20??.csv"))
    if not paths: raise Stop("private_feed_missing")
    blocked=set()
    for name in ("corrections.json","period-enrichments.json"):
        path=folder/name
        if path.exists():
            data=json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data,dict): raise Stop("invalid_overlay")
            blocked.update(data)
    for p in paths:
        with p.open(encoding="utf-8-sig",newline="") as stream:
            for d in csv.DictReader(stream):
                if d.get("status")!="Finished": continue
                if d.get("id") in blocked: d=dict(d,overlay_held=True)
                try: t = instant(d.get("start_utc"))
                except (ValueError,TypeError): continue
                home, away = norm(d.get("home")),norm(d.get("away"))
                if home and away and home != away:
                    index[t,home,away].append(d)
    return index

def result_key(row):
    if not isinstance(row,dict): return None
    h,a=row.get("home"),row.get("away")
    if not isinstance(h,dict) or not isinstance(a,dict): return None
    try: t=instant(row.get("date_utc"))
    except (ValueError,TypeError):return None
    home,away=norm(h.get("name")),norm(a.get("name"))
    if not home or not away or home==away:return None
    return (t,*sorted((home,away)))

def result_candidate(row, yesterday, index):
    if not isinstance(row,dict) or not source_id(row.get("id"),"mt") or row.get("status")!="finished" or row.get("decided_by")!="full_time" or row.get("discipline")!="indoor":
        return "ineligible",0
    c,h,a = row.get("competition"),row.get("home"),row.get("away")
    if not all(isinstance(z,dict) for z in (c,h,a)) or not source_id(c.get("id"),"cp") or not source_id(h.get("team_id"),"tm") or not source_id(a.get("team_id"),"tm") or h["team_id"]==a["team_id"]:
        return "invalid",0
    if c.get("age_group") not in (None,"senior") or c.get("kind")!="league":
        return "ineligible",0
    ft=(h.get("goals"),a.get("goals")); ht=(h.get("ht"),a.get("ht"))
    if not all(intnorm(v) for v in ft) or sum(ft)<30:
        return "invalid",0
    if not all(intnorm(v) for v in ht) or any(x>y for x,y in zip(ht,ft)):
        return "missing_or_invalid_ht",0
    try:
        if not row.get("kickoff_local"): return "date_only",0
        t=instant(row.get("date_utc"))
        if instant(row["kickoff_local"])!=t or t.date()!=yesterday:
            return "invalid_time",0
    except (ValueError,TypeError):
        return "invalid_time",0
    home,away=norm(h.get("name")),norm(a.get("name"))
    if not home or not away or home==away: return "invalid",0
    matches=index.get((t,home,away),[])
    if not matches: return "unlinked_complete",0
    if len(matches)!=1: return "ambiguous",0
    d=matches[0]
    if d.get("overlay_held"): return "existing_overlay_held",0
    if parse_score(d.get("score"))!=ft: return "score_conflict",0
    second=tuple(x-y for x,y in zip(ft,ht))
    fill=0
    for field,want in (("first",ht),("second",second)):
        old=d.get(field)
        if old=="": fill+=1
        elif parse_score(old)!=want: return "period_conflict",0
    # Name+time+score corroboration only, NOT a provider-native identity link.
    return ("name_time_score_gap" if fill else "already_complete"),fill

def rows_payload(body, page):
    if not isinstance(body,dict) or not isinstance(body.get("data"),list) or not isinstance(body.get("meta"),dict):
        raise Stop("bad_payload")
    d,m=body["data"],body["meta"]
    if m.get("page")!=page or m.get("count")!=len(d) or len(d)>50:
        raise Stop("bad_pagination")
    nxt=m.get("next_page")
    if nxt is not None and nxt!=page+1:
        raise Stop("bad_next_page")
    return d,nxt

def run(get, folder, now):
    first=usage(get("/v1/usage",{}),now)
    index=feed_index(folder)
    calls=0
    results=[]
    for page in (1,2):
        # Provider docs: most adult leagues have age_group=null; filtering senior would exclude them.
        data,nxt=rows_payload(get("/v1/results/yesterday",{"per_page":50,"page":page,"kind":"league","discipline":"indoor"}),page)
        calls+=1
        results.extend(data)
        if nxt is None:break
    results_partial=nxt is not None
    count=Counter(); cells=0
    ids=Counter(r.get("id") for r in results if isinstance(r,dict) and isinstance(r.get("id"),str))
    contexts=Counter(k for r in results if (k:=result_key(r)) is not None)
    for r in results:
        if isinstance(r,dict) and isinstance(r.get("id"),str) and ids[r["id"]]>1:
            count["duplicate_source_id"]+=1
            continue
        if result_key(r) is not None and contexts[result_key(r)]>1:
            count["duplicate_context"]+=1
            continue
        category,n=result_candidate(r,now.date()-timedelta(days=1),index)
        count[category]+=1; cells+=n
    metadata={}
    # One page per country, old season; no claim of complete pagination.
    for country in COUNTRIES:
        if calls>=CAP:raise Stop("budget")
        data,nxt=rows_payload(get("/v1/meta/completeness",{"country":country,"season":"2020/21","per_page":50,"page":1}),1)
        calls+=1
        filtered=[r for r in data if isinstance(r,dict) and r.get("country")==country and r.get("season")=="2020/21" and r.get("discipline")=="indoor"]
        comp_ids=Counter(r.get("competition_id") for r in filtered if source_id(r.get("competition_id"),"cp"))
        unique=[r for r in filtered if source_id(r.get("competition_id"),"cp") and comp_ids[r["competition_id"]]==1 and intnorm(r.get("results"))]
        fields=("half_time_pct","with_player_lines_pct","shots_pct","saves_pct","shots_faced_pct")
        metadata[country]={"rows":len(data),"eligible_rows":len(unique),"held":len(filtered)-len(unique),"provider_results":sum(r["results"] for r in unique),"metadata_99plus":{f:sum(type(r.get(f)) in (int,float) and 99<=r[f]<=100 for r in unique) for f in fields},"partial":nxt is not None}
    final=usage(get("/v1/usage",{}),now,remaining=0)
    if final-first!=calls: raise Stop("usage_delta_unverified")
    return {"data_calls":calls,"account_checks":2,"usage_verified":True,"plan":"free","remaining":50-final,"result_rows":len(results),"results_partial":results_partial,"classification":dict(count),"candidate_missing_half_cells":cells,"history_metadata_2020_21":metadata,"canonical_ready":0}

def main():
    key=os.environ.get("HBA","")
    sha=os.environ.get("HBA_APPROVED_SHA","")
    if not key or not SHA.fullmatch(sha) or sha!=os.environ.get("GITHUB_SHA") or os.environ.get("HBA_APPROVAL")!=APPROVAL or os.environ.get("HBA_FREE_CONFIRMED")!="true" or os.environ.get("HBA_PILOT_ENABLED")!="on":
        print(json.dumps({"status":"gate_closed"}));return 1
    try:
        report=run(lambda p,q:transport(key,p,q),Path("private-hdb/feed"),now_utc())
        print(json.dumps(report,sort_keys=True));return 0
    except Stop as e:
        print(json.dumps({"status":"stopped","reason":str(e)}));return 1
    except Exception:
        print(json.dumps({"status":"stopped","reason":"unexpected_error"}));return 1

if __name__=="__main__":
    sys.exit(main())
