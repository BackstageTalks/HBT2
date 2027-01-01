"""HB REcodeX v2 research runner: one reusable quota journal, no runtime jobs.

Do not dispatch the previous pilot or bulk jobs with this runner. Their existing
private claims are recognized and targets remain consumed. No automatic import.
"""
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError, URLError

import blinq_quota as q
import hbt_recodex_pilot as m
import hbt_recodex_collect as old

PROVIDER="recodex-handball"
SWITCH="HBT_RECODEX_QUOTA_V2_ENABLED"
APPROVAL="RECODEX HB QUOTA V2"
MAX_TOTAL=450

def config(env,raw,clock,keys):
    q.require(env.get("GITHUB_REPOSITORY")==m.CODE_REPO and env.get("GITHUB_REF")=="refs/heads/main"
              and env.get("GITHUB_EVENT_NAME") in ("workflow_dispatch","schedule")
              and env.get("GITHUB_RUN_ATTEMPT")=="1" and env.get("SPORT_SPLIT_ENABLED")=="on"
              and env.get(SWITCH)=="on" and env.get("HBT_RECODEX_PILOT_ENABLED")!="on"
              and env.get("HBT_RECODEX_COLLECTION_ENABLED")!="on" and env.get("HBT_RECODEX_V2_APPROVAL")==APPROVAL
              and m.SHA.fullmatch(env.get("GITHUB_SHA",""))
              and env.get("HBT_RECODEX_V2_APPROVED_SHA")==env.get("GITHUB_SHA"),"gate-closed")
    q.require(hashlib.sha256(raw).hexdigest()==env.get("HBT_RECODEX_V2_PLAN_SHA"),"plan-pin-invalid")
    plan=m.parse(raw)
    q.require(set(plan)=={"schema","mode","accounts","max_total","allow_lineups","extra_history_days"}
              and plan["schema"]==2 and plan["mode"] in old.MODES
              and (env["GITHUB_EVENT_NAME"]!="schedule" or plan["mode"]=="daily")
              and type(plan["allow_lineups"]) is bool and type(plan["max_total"]) is int
              and 1<=plan["max_total"]<=MAX_TOTAL,"plan-invalid")
    days=plan["extra_history_days"]
    q.require(isinstance(days,list) and len(days)<=3000 and len(set(days))==len(days)
              and all(m.day(x)<clock.date() for x in days)
              and (plan["mode"]=="history" or not days),"history-scope-invalid")
    accounts=plan["accounts"]
    q.require(isinstance(accounts,list) and 1<=len(accounts)<=len(m.ALIASES),"accounts-invalid")
    aliases=set();ids=set();fps=set()
    for entry in accounts:
        q.require(set(entry)=={"entitlement","max_calls"} and type(entry["max_calls"]) is int
                  and 1<=entry["max_calls"]<=q.CAP,"account-plan-invalid")
        e=entry["entitlement"]
        q.require(e.get("provider")==PROVIDER and e.get("alias") in m.ALIASES,"provider-scope-invalid")
        q.validate_entitlement(e,keys.get(e["alias"]),clock)
        q.require(e["alias"] not in aliases and e["account"] not in ids and e["fingerprint"] not in fps,
                  "duplicate-account-or-key")
        aliases.add(e["alias"]);ids.add(e["account"]);fps.add(e["fingerprint"])
    run_id=env.get("GITHUB_RUN_ID","")
    q.require(re.fullmatch(r"[1-9][0-9]{0,20}",run_id),"run-invalid")
    return dict(plan,run_id=run_id)

class Archive(m.Archive):
    """Same private CAS branch, no competing quota store."""
    def records(self):
        claims=old.read_records(self,"claims");receipts=old.read_records(self,"receipts")
        q.require(set(receipts)<=set(claims),"receipt-without-claim")
        for key,p in receipts.items():
            c=claims[key]
            q.require(p.get("source")==PROVIDER and p.get("target")==c.get("target")
                      and p.get("canonical_ready")==0,"receipt-scope-invalid")
            if c.get("schema")==2:
                q.require(p.get("quota",{}).get("claim_id")==key,"receipt-scope-invalid")
        return claims,receipts
    def reserve_quota(self,e,key,clock,run_id,target):
        claims,receipts=self.records()
        cid,c=q.reserve(e,key,clock,run_id,target,claims,quota_receipts(receipts))
        self.append(m.ROOT/"claims"/(cid+".json"),m.packed(c))
        return cid,c

def quota_receipts(receipts):
    return {k:v.get("quota") for k,v in receipts.items() if isinstance(v.get("quota"),dict)}

class TransportFailure(Exception):
    def __init__(self,reason,headers=None,body_bytes=0):
        self.reason,self.headers,self.body_bytes=reason,headers,body_bytes

def transport(key,target,e,clock):
    url=m.BASE+m.route(target,clock)
    request=Request(url,headers={"X-RapidAPI-Key":key,"X-RapidAPI-Host":m.HOST,
                                 "Accept":"application/json","Accept-Encoding":"identity","User-Agent":"BlinQ-HB-quota-v2/1.0"})
    try:
        try:
            response=build_opener(ProxyHandler({}),m.NoRedirect()).open(request,timeout=30)
        except HTTPError as exc:
            with exc:
                if exc.code in (401,403):raise TransportFailure("auth")
                if exc.code==429:raise TransportFailure("rate")
                if 500<=exc.code<=599:raise TransportFailure("server",exc.headers)
                if exc.code!=204:raise TransportFailure("other")
                return None,b"",exc.headers
        with response:
            if response.geturl()!=url or response.code not in (200,204):
                raise TransportFailure("other")
            if response.headers.get("Content-Encoding","identity").lower()!="identity":
                raise TransportFailure("body")
            lengths=response.headers.get_all("Content-Length")
            if lengths and (len(lengths)!=1 or not lengths[0].isdigit() or int(lengths[0])>e["max_body_bytes"]):
                raise TransportFailure("body")
            raw=response.read(e["max_body_bytes"]+1)
            if len(raw)>e["max_body_bytes"] or (lengths and len(raw)!=int(lengths[0])):
                raise TransportFailure("body")
            if response.code==204:
                if raw:raise TransportFailure("body")
                return None,b"",response.headers
            try:
                body=m.parse(raw)
                if not isinstance(body,dict) or body.get("error"):raise ValueError()
            except Exception:
                raise TransportFailure("body") from None
            return body,raw,response.headers
    except TransportFailure:raise
    except (TimeoutError,URLError,OSError):raise TransportFailure("timeout") from None
    except Exception:raise TransportFailure("other") from None

def run(plan,keys,archive,get=transport,clock=m.now,pause=time.sleep):
    claims,receipts=archive.records()
    q.require(not any(c.get("provider")==PROVIDER and c.get("run_id")==plan["run_id"] for c in claims.values()),"run-already-reserved")
    # Immutable read pin for this run, no daily dashboard/config revision required.
    hdb_sha=archive.remote_sha("hbt-state")
    index=archive.hdb_index(hdb_sha)
    queue=old.make_queue(plan,index,claims,receipts,clock())
    # Partition once. Never move a target to another account after a failure.
    parts=[];offset=0
    for entry in plan["accounts"]:
        e=entry["entitlement"];key=keys[e["alias"]]
        try:
            b=q.budget(e,key,clock(),claims,quota_receipts(receipts))
            count=0 if b["quarantine"] else min(entry["max_calls"],b["remaining"],
                b["month_remaining"]//e["max_billable_bytes"],plan["max_total"]-offset)
        except q.Hold:count=0
        targets=queue[offset:offset+count];offset+=len(targets)
        parts.append([e,key,targets,False])
    totals={"reserved":0,"attempted":0,"confirmed":0,"uncertain":0,"failed":0,"usable":0,"canonical_ready":0}
    consecutive=0
    seen={v["event_id"] for v in old.native_pool(receipts)}
    for i in range(max((len(w[2]) for w in parts),default=0)):
        for w in parts:
            e,key,targets,stopped=w
            if stopped or i>=len(targets):continue
            if consecutive>=3:return dict(totals,stopped_after_three=True)
            target=targets[i];before=clock()
            try:
                prior=archive.prior(target["event_id"]) if "event_id" in target else None
                cid,c=archive.reserve_quota(e,key,before,plan["run_id"],target)
            except q.Hold:
                w[3]=True
                continue
            # Any CAS/network ambiguity from append escapes: never send uncommitted claims.
            totals["reserved"]+=1
            packet=dict(schema=2,source=PROVIDER,target=target,attempted=False,status="hold",canonical_ready=0)
            try:
                pause(0.35)
                q.require(clock()+m.timedelta(minutes=1)<q.stamp(c["day_reset"]) and clock()+m.timedelta(minutes=1)<q.stamp(c["month_reset"]),"reset-too-close")
                packet["attempted"]=True;totals["attempted"]+=1
                body,raw,headers=get(key,target,e,clock())
                receipt=q.confirmed(cid,c,headers,clock(),len(raw),e["max_body_bytes"])
                values,held=m.normalize(body,target,prior)
                if target["kind"]=="day":
                    fresh=[]
                    for v in values:
                        if v["event_id"] in seen:
                            held["previous-native-id-held"]+=1
                            continue
                        fresh.append(v);seen.add(v["event_id"])
                    values=fresh
                packet.update(status="ok" if values else "no-usable",normalized=values,held=dict(held),
                              source_sha256=hashlib.sha256(raw).hexdigest(),source_bytes=len(raw),hdb_sha=hdb_sha)
                totals["confirmed"]+=1;totals["usable"]+=len(values);consecutive=0
            except TransportFailure as exc:
                consecutive+=1;totals["failed"]+=1
                # A 5xx can continue only with an exact proof of the reserved decrement;
                # no body/identity accepted. Timeout/auth/429 never continue this account.
                receipt=None
                if exc.reason=="server" and exc.headers is not None:
                    try:
                        receipt=q.confirmed(cid,c,exc.headers,clock(),exc.body_bytes,e["max_body_bytes"])
                    except q.Hold:pass
                if receipt is None:
                    receipt=q.uncertain(cid,c,clock(),exc.reason)
                    totals["uncertain"]+=1;w[3]=True
                else:totals["confirmed"]+=1
            except Exception:
                consecutive+=1;totals["failed"]+=1;totals["uncertain"]+=1;w[3]=True
                receipt=q.uncertain(cid,c,clock(),"headers")
            packet["quota"]=receipt
            archive.save(cid,packet)
    return totals

def main():
    if os.environ.get(SWITCH)!="on":
        print('{"status":"disabled","provider_calls":0,"canonical_ready":0}')
        return 0
    result={}
    try:
        keys={alias:os.environ.pop(alias,"") for alias in m.ALIASES}
        with tempfile.TemporaryDirectory(prefix="hbt-recodex-quota-v2-") as directory:
            archive=Archive(Path(directory)/"state")
            plan=config(os.environ,archive.plan_data(os.environ["HBT_RECODEX_V2_PLAN_SHA"]),m.now(),keys)
            result=run(plan,keys,archive)
        failed=bool(result.get("failed"))
        print(json.dumps({"status":"hold" if failed else "ok",**result},sort_keys=True));return int(failed)
    except Exception:
        print(json.dumps({"status":"hold","canonical_ready":0,**result},sort_keys=True));return 1
if __name__=="__main__":sys.exit(main())
