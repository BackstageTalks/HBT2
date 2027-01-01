"""Separate, default-OFF REcodeX HB research collector, stacked on isolated pilot.

Same private branch and immutable one-call claims as the pilot. No production writes.
"""
from collections import Counter, defaultdict
from datetime import timedelta, date
import hashlib, json, os, re, sys, tempfile, time
from pathlib import Path
import hbt_recodex_pilot as m

APPROVAL="RECODEX HB BOUNDED RESEARCH COLLECTION"
MODES={"history","details","daily"}
MAX_TOTAL=450
BANDWIDTH_MIN=1_000_000_000
BANDWIDTH_RESERVE=32_000_000  # conservative local reserve; not a provider billing guarantee
MAX_PROOF_AGE=timedelta(minutes=10)

def gate(env):
    m.require(env.get("GITHUB_REPOSITORY")==m.CODE_REPO and env.get("GITHUB_REF")=="refs/heads/main"
        and env.get("GITHUB_EVENT_NAME") in ("workflow_dispatch","schedule") and env.get("GITHUB_RUN_ATTEMPT")=="1"
        and env.get("SPORT_SPLIT_ENABLED")=="on" and env.get("HBT_RECODEX_COLLECTION_ENABLED")=="on"
        and env.get("HBT_RECODEX_COLLECTION_APPROVAL")==APPROVAL
        and bool(m.SHA.fullmatch(env.get("GITHUB_SHA","")))
        and env.get("HBT_RECODEX_COLLECTION_APPROVED_SHA")==env.get("GITHUB_SHA"),"gate-closed")
    mode=env.get("HBT_RECODEX_COLLECTION_MODE")
    m.require(mode in MODES and (env["GITHUB_EVENT_NAME"]!="schedule" or mode=="daily")
              and (mode!="daily" or env.get("HBT_RECODEX_DAILY_ENABLED")=="on"),"mode-gate-closed")
    m.require(re.fullmatch(r"[0-9a-f]{64}",env.get("HBT_RECODEX_COLLECTION_PLAN_SHA","")),"plan-pin-invalid")
    return mode

def config(env,raw,clock):
    mode=gate(env)
    m.require(hashlib.sha256(raw).hexdigest()==env["HBT_RECODEX_COLLECTION_PLAN_SHA"],"plan-pin-invalid")
    p=m.parse(raw)
    m.require(isinstance(p,dict) and set(p)=={"schema","mode","verified_at","free_hard_cap",
        "no_paid","no_shared_consumer","independent_accounts","hdb_sha","accounts","max_total","allow_lineups","extra_history_days"}
        and p["schema"]==2 and p["mode"]==mode and type(p["free_hard_cap"]) is int and p["free_hard_cap"]==m.CAP
        and all(p[k] is True for k in ("no_paid","no_shared_consumer","independent_accounts"))
        and type(p["allow_lineups"]) is bool and isinstance(p["hdb_sha"],str) and m.SHA.fullmatch(p["hdb_sha"]),"plan-unverified")
    extra=p["extra_history_days"]
    m.require(isinstance(extra,list) and len(extra)<=3000 and len(set(extra))==len(extra) and all(date(2020,1,1)<=m.day(d)<clock.date() for d in extra),"unverified-history-days")
    m.require(mode=="history" or not extra,"unverified-history-days")
    verified=m.dt(p["verified_at"]); m.require(timedelta(0)<=clock-verified<=MAX_PROOF_AGE,"proof-stale")
    rows=p["accounts"]
    m.require(isinstance(rows,list) and 1<=len(rows)<=len(m.ALIASES),"invalid-plan")
    aliases=set();accounts=set();total=0
    for r in rows:
        m.require(isinstance(r,dict) and set(r)=={"alias","account","remaining","reset","bandwidth_free_bytes","bandwidth_window_reset","verified_at","max_calls"},"invalid-plan")
        a,c=r["alias"],r["account"]
        m.require(a in m.ALIASES and isinstance(c,str) and m.ACCOUNT.fullmatch(c) and a not in aliases and c not in accounts,"duplicate-account")
        aliases.add(a);accounts.add(c)
        m.require(type(r["remaining"]) is int and type(r["max_calls"]) is int and 1<=r["max_calls"]<=r["remaining"]<=m.CAP,"quota-unverified")
        m.require(type(r["bandwidth_free_bytes"]) is int and BANDWIDTH_MIN+BANDWIDTH_RESERVE*r["max_calls"]<=r["bandwidth_free_bytes"]<=10_240_000_000,
                  "bandwidth-unverified")
        m.require(timedelta(minutes=2)<m.dt(r["reset"])-clock<=timedelta(days=1),"invalid-reset-window")
        m.require(timedelta(0)<=verified-m.dt(r["verified_at"])<=MAX_PROOF_AGE and timedelta(0)<=clock-m.dt(r["verified_at"])<=MAX_PROOF_AGE,"account-proof-stale")
        m.require(clock+timedelta(minutes=5)<m.dt(r["bandwidth_window_reset"])<=clock+timedelta(days=32),"bandwidth-window-unverified")
        total+=r["max_calls"]
    m.require(type(p["max_total"]) is int and 1<=p["max_total"]<=min(total,MAX_TOTAL),"total-cap")
    m.require(re.fullmatch(r"[1-9][0-9]{0,20}",env.get("GITHUB_RUN_ID","")),"run-id-invalid")
    return dict(p,run_id=env["GITHUB_RUN_ID"],plan_hash=env["HBT_RECODEX_COLLECTION_PLAN_SHA"])

def read_records(archive,folder):
    """Preserve filename (claim digest); no guesses and no duplicate receipts."""
    archive.clean()
    d=archive.safe(m.ROOT/folder)
    out={}
    for f in sorted(d.glob("*.json")):
        m.require(re.fullmatch(r"[0-9a-f]{64}\.json",f.name) and not f.is_symlink(),"unexpected-state-files")
        data=m.parse(f.read_bytes())
        m.require(isinstance(data,dict),"invalid-record")
        if folder=="claims":
            m.require(hashlib.sha256(m.packed(data)).hexdigest()==f.stem,"invalid-claim-digest")
        out[f.stem]=data
    return out

def pilot_proven(row,claims,receipts):
    """A successful #24 one-call discovery proof, not another app alias's proof."""
    relevant=[]
    for key,claim in claims.items():
        if claim.get("alias")==row["alias"] and claim.get("account")==row["account"] and claim.get("collector") is None:
            receipt=receipts.get(key)
            if isinstance(receipt,dict) and claim.get("target",{}).get("kind")=="day" and claim.get("max_calls")==1 \
                and receipt.get("source")=="recodex-handball" and receipt.get("target")==claim.get("target") \
                and receipt.get("status")=="ok" and receipt.get("attempted") is True \
                and receipt.get("remaining_after")==claim.get("remaining_before",-10)-1 and receipt.get("normalized"):
                relevant.append(claim)
    return bool(relevant)

def bounds(row,claims,clock):
    """Count all attempts reserved by pilot + all collectors; interrupted claims stay spent."""
    window=rolling=0
    reset=m.dt(row["reset"])
    for claim in claims.values():
        m.require(isinstance(claim,dict) and claim.get("schema")==1 and claim.get("max_calls")==1,"invalid-claim")
        if claim.get("alias")!=row["alias"] and claim.get("account")!=row["account"]: continue
        m.require(claim.get("alias")==row["alias"] and claim.get("account")==row["account"],"account-alias-changed")
        start,previous_reset=m.dt(claim["claimed_at"]),m.dt(claim["reset"])
        m.require(start<=clock and start<previous_reset,"invalid-claim")
        if clock<previous_reset:
            m.require(previous_reset==reset,"reset-window-changed")
            window+=1
        if clock-start<timedelta(days=1):rolling+=1
    return max(0,min(m.CAP-window,m.CAP-rolling,row["remaining"]))

def bandwidth_budget(row,claims,clock,reset,proof,run_id,plan_hash):
    """Accommodate only post-proof reservations because dashboard already includes older actual traffic.

    All reserved calls count even when crashed, and maximum monthly headroom kept.
    No automated request unless the separately approved proof confirms no-paid use.
    """
    used=0
    for claim in claims.values():
        if claim.get("alias")==row["alias"] or claim.get("account")==row["account"]:
            m.require(claim.get("alias")==row["alias"] and claim.get("account")==row["account"],"account-alias-changed")
            if m.dt(claim["claimed_at"])>=proof:
                # Any pilot or other workflow after proof invalidates original snapshot; same collector claims are reserved.
                m.require(claim.get("collector") == "bulk-v1" and claim.get("bandwidth_window_reset")==reset
                          and claim.get("run_id")==run_id and claim.get("plan_hash")==plan_hash,
                          "bandwidth-proof-stale")
                used+=BANDWIDTH_RESERVE
    return max(0,(row["bandwidth_free_bytes"]-BANDWIDTH_MIN-used)//BANDWIDTH_RESERVE)

def target_key(target):
    return json.dumps(target,sort_keys=True,separators=(",",":"))

def identity(row):
    return tuple(json.dumps(row[k],sort_keys=True) for k in ("event_id","competition_id","category_id","home_id","away_id","home","away","start_utc","final"))

def native_pool(receipts):
    pool=defaultdict(list)
    for record in receipts.values():
        if record.get("status")!="ok":continue
        for row in record.get("normalized",[]):
            if isinstance(row,dict) and m.native(row.get("event_id")):
                pool[row["event_id"]].append(row)
    result=[]
    for rows in pool.values():
        try:
            periods={json.dumps([r.get("first"),r.get("second")]) for r in rows if r.get("first") is not None}
            if len({identity(r) for r in rows})==1 and len(periods)<=1:
                result.append(next((r for r in rows if r.get("first") is not None),rows[0]))
        except (KeyError,TypeError,ValueError):
            continue
    return result

def candidate_dates(index,clock,mode):
    """Highest net missing halves first; no subsequent result calls for complete HDB dates."""
    gaps=Counter()
    for (start,_,_),rows in index.items():
        if len(rows)!=1:continue
        r=rows[0]
        if r.get("held") or m.score(r.get("score")) is None:continue
        if not (date(2020,1,1)<=start.date()<clock.date()):continue
        if mode=="daily" and (clock.date()-start.date()).days>2:continue
        gaps[start.date().isoformat()]+=int(r.get("first")=="")+int(r.get("second")=="")
    return [{"kind":"day","day":d} for d,n in sorted(gaps.items(),key=lambda x:(-x[1],x[0])) if n>0]

def candidate_details(pool,index,clock,mode,allow_lineups):
    """Exact source-native prior + unique existing HDB start/ordered names/FT corroboration."""
    out=[]
    for v in pool:
        try:
            start=m.dt(v["start_utc"])
            if not (date(2020,1,1)<=start.date()<clock.date()):continue
            if mode=="daily" and (clock.date()-start.date()).days>2:continue
            matches=index.get((start,m.norm(v["home"]),m.norm(v["away"])),[])
            if len(matches)!=1 or matches[0].get("held") or m.score(matches[0].get("score"))!=v["final"]:continue
            r=matches[0]
            priority=(0 if r.get("first")=="" or r.get("second")=="" else 1,-start.timestamp(),v["event_id"])
            # Detail route only if pre-existing source result did NOT supply the halves.
            if v.get("first") is None and (r.get("first")=="" or r.get("second")==""):
                out.append((priority+(0,),{"kind":"detail","event_id":v["event_id"]}))
            out.append((priority+(1,),{"kind":"statistics","event_id":v["event_id"]}))
            if allow_lineups:out.append((priority+(2,),{"kind":"lineups","event_id":v["event_id"]}))
        except (KeyError,TypeError,ValueError,OverflowError,OSError):continue
    return [t for _,t in sorted(out,key=lambda item:item[0])]

def make_queue(p,index,claims,receipts,clock):
    already={target_key(c["target"]) for c in claims.values()}
    # A prior claim, even failed/no-data, is not automatically repeated.
    mode=p["mode"];targets=[]
    if mode=="daily":targets.append({"kind":"day","day":(clock.date()-timedelta(days=1)).isoformat()})
    if mode in ("history","daily"):targets+=candidate_dates(index,clock,mode)
    if mode=="history":targets += [{"kind":"day","day":d} for d in sorted(p["extra_history_days"])]
    if mode in ("details","daily"):targets+=candidate_details(native_pool(receipts),index,clock,mode,p["allow_lineups"])
    unique=[];seen=set()
    for target in targets:
        key=target_key(target)
        if key not in already and key not in seen:
            unique.append(target);seen.add(key)
    return unique

def cap_assignment(p,queue,claims,receipts,clock):
    # Explicit account partitions, no fallback after any stop or shortage.
    parts=[];offset=0
    for row in p["accounts"]:
        proof=m.dt(row["verified_at"])
        m.require(pilot_proven(row,claims,receipts),"pilot-proof-missing")
        # No same-account claim after dashboard snapshot (other than this run's later reservations).
        m.require(not any((c.get("alias")==row["alias"] or c.get("account")==row["account"]) and m.dt(c["claimed_at"])>=proof for c in claims.values()),
                  "quota-proof-stale")
        available=min(row["max_calls"],bounds(row,claims,clock),max(0,p["max_total"]-offset))
        available=min(available,bandwidth_budget(row,claims,clock,row["bandwidth_window_reset"],proof,p["run_id"],p["plan_hash"]))
        # Never silently take more requests under another account because one was exhausted.
        if available!=min(row["max_calls"],max(0,p["max_total"]-offset)):
            raise m.Hold("account-budget-insufficient")
        targets=queue[offset:offset+available]
        if targets:parts.append((row,targets));offset+=len(targets)
        if offset>=min(len(queue),p["max_total"]):break
    return parts

class BulkArchive(m.Archive):
    def records(self):
        claims=read_records(self,"claims");receipts=read_records(self,"receipts")
        m.require(set(receipts).issubset(claims),"receipt-without-claim")
        for k,r in receipts.items():
            c=claims[k]
            m.require(r.get("schema")==1 and r.get("source")=="recodex-handball" and r.get("target")==c.get("target")
                      and type(r.get("attempted")) is bool and r.get("status") in ("ok","no-usable","hold") and r.get("canonical_ready")==0,"invalid-receipt")
        return claims,receipts
    def reserve_bulk(self,row,target,clock,p,used):
        claims,receipts=self.records()
        proof=m.dt(row["verified_at"])
        # First call must have fresh dashboard proof. Later calls in this run
        # require a recent exact previous committed header receipt in the same window.
        m.require(clock<m.dt(row["reset"])-timedelta(minutes=1) and clock<m.dt(row["bandwidth_window_reset"])-timedelta(minutes=2),"proof-or-window-stale")
        if used==0:
            m.require(timedelta(0)<=clock-proof<=MAX_PROOF_AGE,"proof-or-window-stale")
        else:
            chain=[(c,receipts.get(k)) for k,c in claims.items() if c.get("alias")==row["alias"] and c.get("account")==row["account"] and c.get("run_id")==p["run_id"]]
            m.require(len(chain)==used and all(isinstance(r,dict) and r.get("status") in ("ok","no-usable") and r.get("attempted") is True and r.get("remaining_after")==c.get("remaining_before",-10)-1 and c.get("plan_hash")==p["plan_hash"] and c.get("reset")==row["reset"] for c,r in chain),"quota-chain-unverified")
            previous=max(chain,key=lambda pair:m.dt(pair[0]["claimed_at"]))[1]
            m.require(previous.get("remaining_after")==row["remaining"] and timedelta(0)<=clock-m.dt(previous.get("captured_at"))<=timedelta(minutes=8),"quota-chain-unverified")
        m.require(bounds(row,claims,clock)>0 and bandwidth_budget(row,claims,clock,row["bandwidth_window_reset"],proof,p["run_id"],p["plan_hash"])>0,"account-budget-insufficient")
        m.require(not any(target_key(c["target"])==target_key(target) for c in claims.values()),"target-already-claimed")
        record={"schema":1,"alias":row["alias"],"account":row["account"],"reset":row["reset"],
                "claimed_at":m.iso(clock),"target":target,"remaining_before":row["remaining"],"max_calls":1,
                "collector":"bulk-v1","mode":p["mode"],"run_id":p["run_id"],"plan_hash":p["plan_hash"],"bandwidth_window_reset":row["bandwidth_window_reset"],
                "bandwidth_reserve":BANDWIDTH_RESERVE,"bandwidth_free_before":row["bandwidth_free_bytes"]}
        key=hashlib.sha256(m.packed(record)).hexdigest()
        self.append(m.ROOT/"claims"/(key+".json"),m.packed(record))
        return key

def run(p,keys,archive,get=m.transport,clock=m.now,pause=time.sleep,audit=None):
    audit={} if audit is None else audit
    totals=Counter();audit["totals"]=totals
    for r in p["accounts"]:
        audit["alias"]=r["alias"]
        m.require(isinstance(keys.get(r["alias"]),str) and keys[r["alias"]].strip(),"missing-key")
    m.require(len({keys[r["alias"]] for r in p["accounts"]})==len(p["accounts"]),"duplicate-key")
    audit.pop("alias",None)
    claims,receipts=archive.records()
    index=archive.hdb_index(p["hdb_sha"])
    queue=make_queue(p,index,claims,receipts,clock())
    parts=cap_assignment(p,queue,claims,receipts,clock())
    totals["planned_targets"]=sum(len(ts) for _,ts in parts)
    seen=set(v["event_id"] for v in native_pool(receipts))
    # Interleave fixed partitions, first proof call for all selected accounts while fresh.
    work=[{"original":r,"row":dict(r),"targets":ts,"used":0} for r,ts in parts]
    while any(w["used"]<len(w["targets"]) for w in work):
        for w in work:
            used=w["used"]
            if used>=len(w["targets"]):continue
            original,row,target=w["original"],w["row"],w["targets"][used]
            audit["alias"]=row["alias"]; now=clock()
            m.require(totals["attempts"]<p["max_total"] and used<original["max_calls"],"total-cap")
            m.require(now<m.dt(row["reset"])-timedelta(minutes=2) and (used>0 or timedelta(0)<=now-m.dt(row["verified_at"])<=MAX_PROOF_AGE),"proof-or-window-stale")
            prior=archive.prior(target["event_id"]) if "event_id" in target else None
            # One request per immutable reservation. No exception path retries transport.
            claim=archive.reserve_bulk(row,target,now,p,used)
            packet={"schema":1,"source":"recodex-handball","status":"hold","target":target,"attempted":False,"canonical_ready":0}
            try:
                pause(0.35)
                before=clock()
                m.require(now<=before<m.dt(row["reset"])-timedelta(minutes=1)
                          and before<m.dt(row["bandwidth_window_reset"])-timedelta(minutes=2)
                          and (timedelta(0)<=before-m.dt(w["captured_at"])<=timedelta(minutes=8)
                               if used else timedelta(0)<=before-m.dt(row["verified_at"])<=MAX_PROOF_AGE),"proof-or-window-stale")
                packet["attempted"]=True;totals["attempts"]+=1;w["used"]+=1
                body,raw,left=get(keys[row["alias"]],target,row,before)
                m.require(left==row["remaining"]-1,"quota-delta-unverified")
                # Actual observed bytes bounded locally. Reserved worst-case byte buffer
                # is deliberately larger; owner must still verify provider billing safeguards.
                m.require(len(raw)<=m.MAX_BYTES,"too-large")
                values,held=m.normalize(body,target,prior)
                if target["kind"]=="day":
                    fresh=[]
                    for v in values:
                        if v["event_id"] in seen:
                            held["previous-native-id-held"]+=1
                            continue
                        fresh.append(v);seen.add(v["event_id"])
                    values=fresh
                matches,cells=m.comparison(values,index) if target["kind"] in ("day","detail") else ({},0)
                packet.update(status="ok" if values else "no-usable",normalized=values,held=dict(held),hdb_sha=p["hdb_sha"],
                              comparison=matches,candidate_missing_half_fields=cells,source_sha256=hashlib.sha256(raw).hexdigest(),
                              source_bytes=len(raw),remaining_after=left,captured_at=m.iso(clock()))
            except Exception as exc:
                archive.save(claim,{"schema":1,"source":"recodex-handball","status":"hold","target":target,"attempted":packet["attempted"],"canonical_ready":0,
                    "reason":str(exc) if isinstance(exc,m.Hold) and m.SAFE.fullmatch(str(exc)) else "unexpected-hold"})
                raise
            archive.save(claim,packet)
            row["remaining"]=left
            w["captured_at"]=packet["captured_at"]
            totals["saved_receipts"]+=1
            if target["kind"] in ("day","detail"):
                totals["completed"]+=len(values);totals["halves"]+=sum(v.get("first") is not None for v in values)
            totals["stat_values"]+=sum(2*len(v.get("statistics",{})) for v in values)
            totals["lineups"]+=sum("lineups" in v for v in values)
            totals["candidate_missing_half_fields"]+=cells;totals["held"]+=sum(held.values())
            for k,v in matches.items():totals["comparison_"+k]+=v
    audit.pop("alias",None)
    return dict(totals,canonical_ready=0)

def main():
    status="hold";reason="unexpected-hold";result={};audit={}
    try:
        gate(os.environ)
        keys={a:os.environ.pop(a,"") for a in m.ALIASES}
        with tempfile.TemporaryDirectory(prefix="hbt-recodex-bulk-") as directory:
            archive=BulkArchive(Path(directory)/"state")
            p=config(os.environ,archive.plan_data(os.environ["HBT_RECODEX_COLLECTION_PLAN_SHA"]),m.now())
            result=run(p,keys,archive,audit=audit)
        status="ok";reason="none"
    except m.Hold as exc:reason=str(exc) if m.SAFE.fullmatch(str(exc)) else "unexpected-hold"
    except Exception:pass
    if status!="ok":result=dict(audit.get("totals",{}),canonical_ready=0)
    if audit.get("alias") in m.ALIASES:result["stopped_alias"]=audit["alias"]
    print(json.dumps({"status":status,"reason":reason,**result},sort_keys=True))
    return 0 if status=="ok" else 1
if __name__=="__main__":sys.exit(main())
