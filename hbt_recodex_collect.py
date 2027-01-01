"""Default-off, batch-reserved HB research collection."""
from collections import Counter, defaultdict
from datetime import timedelta, date
import hashlib, json, os, re, sys, tempfile, time
from pathlib import Path
import hbt_recodex_pilot as m

import blinq_quota as q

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

def candidate_details(pool,index,clock,mode,allow_lineups):
    """Exact source-native prior + unique existing HDB start/ordered names/FT corroboration."""
    out=[]
    for v in pool:
        try:
            start=m.dt(v["start_utc"])
            if not (date(2020,1,1)<=start.date()<clock.date()):continue

            matches=index.get((start,m.norm(v["home"]),m.norm(v["away"])),[])
            if len(matches)!=1 or matches[0].get("held") or m.score(matches[0].get("score"))!=v["final"]:continue
            r=matches[0]
            priority=(-start.timestamp(),v["event_id"])
            # Detail route only if pre-existing source result did NOT supply the halves.
            if v.get("first") is None and (r.get("first")=="" or r.get("second")==""):
                out.append((priority+(0,),{"kind":"detail","event_id":v["event_id"]}))
            out.append((priority+(1,),{"kind":"statistics","event_id":v["event_id"]}))
            if allow_lineups:out.append((priority+(2,),{"kind":"lineups","event_id":v["event_id"]}))
        except (KeyError,TypeError,ValueError,OverflowError,OSError):continue
    return [t for _,t in sorted(out,key=lambda item:item[0])]


def gate(env):
    m.require(env.get("GITHUB_REPOSITORY")==m.CODE_REPO and env.get("GITHUB_REF")=="refs/heads/main"
              and env.get("GITHUB_EVENT_NAME") in ("schedule","workflow_dispatch")
              and env.get("GITHUB_RUN_ATTEMPT")=="1" and env.get("HBT_RECODEX_COLLECTION_ENABLED")=="on"
              and env.get("HBT_RECODEX_PILOT_ENABLED")!="on"
              and m.SHA.fullmatch(env.get("GITHUB_SHA",""))
              and env.get("HBT_RECODEX_COLLECTION_APPROVED_SHA")==env["GITHUB_SHA"]
              and re.fullmatch(r"[a-f0-9]{64}",env.get("HBT_RECODEX_COLLECTION_PLAN_SHA","")),"disabled")

def config(raw,keys,env,clock):
    gate(env)
    m.require(hashlib.sha256(raw).hexdigest()==env["HBT_RECODEX_COLLECTION_PLAN_SHA"],"plan-pin-invalid")
    plan=m.parse(raw)
    m.require(isinstance(plan,dict) and set(plan)=={"schema","accounts","max_total"}
              and plan["schema"]==3 and type(plan["max_total"]) is int and 1<=plan["max_total"]<=5
              and isinstance(plan["accounts"],list) and 1<=len(plan["accounts"])<=9,"plan-invalid")
    for e in plan["accounts"]:
        m.require(e.get("provider")=="recodex-handball" and e.get("alias") in m.ALIASES,"provider-scope")
        q.validate_entitlement(e,keys.get(e["alias"]),clock)
    return plan

def fetch(key,target,at,e):
    url=m.BASE+m.route(target,at)
    req=m.Request(url,headers={"X-RapidAPI-Key":key,"X-RapidAPI-Host":m.HOST,"Accept":"application/json","Accept-Encoding":"identity"})
    with m.build_opener(m.ProxyHandler({}),m.NoRedirect()).open(req,timeout=30) as res:
        m.require(res.geturl()==url and res.code in (200,204),"bad-response")
        m.require(res.headers.get("Content-Encoding","identity").lower()=="identity","encoding")
        sizes=res.headers.get_all("Content-Length",[])
        m.require(not sizes or len(sizes)==1 and sizes[0].isdigit() and int(sizes[0])<=e["max_body_bytes"],"oversize")
        raw=res.read(e["max_body_bytes"]+1)
        m.require(len(raw)<=e["max_body_bytes"] and (not sizes or len(raw)==int(sizes[0])),"oversize")
        return raw,res.headers

def queue(index,records,at,extra=()):
    pool=native_pool(dict(enumerate(records)))
    prior={v["event_id"]:v for v in pool}
    targets=[dict(kind="day",day=(at.date()-timedelta(days=1)).isoformat())]
    stats=candidate_details(pool,index,at,"daily",False)
    targets.extend(t for t in stats if t["kind"]=="statistics")
    targets.extend(dict(kind="day",day=d) for d in extra)
    return targets,prior

def ledger(archive):
    records=list(archive.load("receipts"))
    legacy=list(archive.load("claims"))
    grants=list(archive.load("grants"))
    rr=list(archive.load("results"))
    results={r["run"]:r for r in rr}
    m.require(len(results)==len(rr) and len({g["run"] for g in grants})==len(grants)
              and set(results)<={g["run"] for g in grants},"invalid-ledger")
    for r in rr:records.extend(r["records"])
    return grants,results,legacy,records

def write(archive,folder,value):
    raw=m.packed(value)
    archive.append(m.ROOT/folder/(hashlib.sha256(raw).hexdigest()+".json"),raw)

def run(archive,keys,run_id,plan,save,get=fetch,clock=m.now,pause=time.sleep,extra=()):
    at=clock()
    sha=archive.remote_sha("hbt-state")
    index=archive.hdb_index(sha)
    grants,results,legacy,records=ledger(archive)
    tasks,prior=queue(index,records,at,extra)
    grant=q.make_grant(plan["accounts"],keys,at,run_id,tasks,grants,results,legacy,plan["max_total"])
    grant["hdb_sha"]=sha
    # Archive.append checks the exact local HEAD against remote and performs a
    # normal fast-forward push with readback. Any failure escapes before GET.
    write(archive,"grants",grant)
    result=dict(schema=3,run=run_id,hdb_sha=sha,grant_sha=hashlib.sha256(q.canonical(grant)).hexdigest(),
                accounts={a["alias"]:[] for a in grant["accounts"]},records=[],canonical_ready=0)
    ent={e["alias"]:e for e in plan["accounts"]}
    stopped=set();failures=values=0
    bounds={a["alias"]:dict(a) for a in grant["accounts"]}
    try:
        # Fixed partition: never reassign a failed/lost target. Round-robin is
        # only execution order, all accounts independently reserved already.
        for i in range(max(len(a["targets"]) for a in grant["accounts"])):
            for a in grant["accounts"]:
                alias=a["alias"];e=ent[alias];b=bounds[alias]
                if alias in stopped or i>=len(a["targets"]) or b["expected_remaining"]<=0:continue
                if failures>=3:break
                pause(.35)
                now=clock()
                if now+m.timedelta(minutes=1)>=q.stamp(grant["end"]):
                    stopped.update(ent);break
                t=a["targets"][i]
                c=dict(b,reserved_bytes=e["max_billable_bytes"])
                rec=dict(target=t,alias=alias,status="hold",attempted_at=now.isoformat())
                result["records"].append(rec)
                receipt=None
                try:
                    raw,headers=get(keys[alias],t,now,e)
                    m.require(len(raw)<=e["max_body_bytes"],"oversize")
                    receipt=q.confirmed(grant["run"],c,headers,clock(),len(raw),e["max_body_bytes"])
                    b.update(limit=receipt["limit"],expected_remaining=receipt["remaining"])
                    data=m.parse(raw) if raw else None
                    normalized,held=m.normalize(data,t,prior.get(t.get("event_id")))
                    rec.update(status="ok" if normalized else "no-usable",normalized=normalized,held=dict(held))
                    values+=sum(2*len(v["statistics"]) if "statistics" in v else 1 for v in normalized)
                    failures=0
                except Exception as exc:
                    code=getattr(exc,"code",None)
                    rec["reason"]="http-"+str(code) if isinstance(code,int) else "request-failed"
                    failures+=1
                    receipt=None
                    # Only a distinct 5xx with exact verified decrement may
                    # continue the account. Charge full billing bound either way.
                    if isinstance(code,int) and 500<=code<=599:
                        try:
                            receipt=q.confirmed(grant["run"],c,exc.headers,clock(),0,e["max_body_bytes"])
                            b.update(limit=receipt["limit"],expected_remaining=receipt["remaining"])
                        except Exception:receipt=None
                    if receipt is None:
                        receipt=q.uncertain(grant["run"],c,clock(),"other")
                        stopped.add(alias)
                    print("::warning::HB",alias,rec["reason"])
                result["accounts"][alias].append(dict(receipt,target=t))
            if failures>=3 or stopped==set(ent):break
    finally:
        save(result)
    print(json.dumps(dict(attempts=len(result["records"]),new_values=values,
                          values_per_call=values/max(1,len(result["records"])),canonical_ready=0)))
    m.require(failures<3 and values,"no-yield-or-circuit-open")
    return result

def main():
    gate(os.environ)
    path=Path(os.environ["RUNNER_TEMP"])/"hb-result.json"
    flush="--flush" in sys.argv
    if flush and not path.exists():return
    with tempfile.TemporaryDirectory() as folder:
        archive=m.Archive(Path(folder)/"state",bootstrap=not flush)
        if flush:
            write(archive,"results",m.parse(path.read_bytes()))
            return
        keys={a:os.environ[a].strip() for a in m.ALIASES if os.getenv(a,"").strip()}
        plan=config(archive.plan_data(os.environ["HBT_RECODEX_COLLECTION_PLAN_SHA"]),keys,os.environ,m.now())
        extra=os.getenv("HB_HISTORY_DAYS","").split()
        for d in extra:m.route(dict(kind="day",day=d),m.now())
        run(archive,keys,os.environ["GITHUB_RUN_ID"],plan,lambda r:path.write_bytes(m.packed(r)),extra=extra)

if __name__=="__main__":
    try:main()
    except Exception:
        print("::error::HB collection or persistence failed")
        sys.exit(1)
