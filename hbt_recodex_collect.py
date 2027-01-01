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
              and env.get("GITHUB_RUN_ATTEMPT")=="1" and env.get("HBT_RECODEX_COLLECTION_ENABLED")=="on","disabled")


def fetch(key,target,at):
    url=m.BASE+m.route(target,at)
    req=m.Request(url,headers={"X-RapidAPI-Key":key,"X-RapidAPI-Host":m.HOST,"Accept":"application/json"})
    with m.build_opener(m.ProxyHandler({}),m.NoRedirect()).open(req,timeout=30) as res:
        m.require(res.geturl()==url and res.code in (200,204),"bad-response")
        raw=res.read(q.MAX_BODY)
        m.require(len(raw)<=m.MAX_BYTES,"oversize")
        return raw,res.headers


def queue(index,records,at,extra=()):
    attempts=Counter(target_key(r["target"]) for r in records)
    done={target_key(r["target"]) for r in records if r["status"]=="ok"}
    pool=native_pool(dict(enumerate(records)))
    prior={v["event_id"]:v for v in pool}
    targets=[dict(kind="day",day=(at.date()-timedelta(days=1)).isoformat())]
    stats=candidate_details(pool,index,at,"daily",False)
    targets.extend(t for t in stats if t["kind"]=="statistics")
    targets.extend(r["target"] for r in records if r["target"]["kind"]=="day")
    targets.extend(dict(kind="day",day=d) for d in extra)
    unique={}
    for t in targets:
        k=target_key(t)
        if k not in done and attempts[k]<3:
            unique[k]=t
    return list(unique.values()),prior


def ledger(archive):
    history=defaultdict(list)
    records=list(archive.load("receipts"))
    for c in archive.load("claims"):
        history[c["alias"]].append(dict(at=m.dt(c["claimed_at"]).timestamp(),count=1))
    results={r["run"]:r for r in archive.load("results")}
    for grant in archive.load("grants"):
        result=results.get(grant["run"])
        if result:
            records.extend(result["records"])
        for alias,row in grant["accounts"].items():
            if result:
                actual=result["accounts"][alias]
                m.require(actual["count"]<=row["count"],"invalid-result")
                row=actual
            else:
                records.extend(dict(target=t,status="lost") for t in row["targets"])
            history[alias].append(row)
    return history,records


def write(archive,folder,value):
    raw=m.packed(value)
    archive.append(m.ROOT/folder/(hashlib.sha256(raw).hexdigest()+".json"),raw)


def run(archive,keys,run_id,save,get=fetch,clock=m.now,pause=time.sleep,limit=5,extra=()):
    at=clock()
    sha=archive.remote_sha("hbt-state")
    index=archive.hdb_index(sha)
    history,records=ledger(archive)
    tasks,prior=queue(index,records,at,extra)
    m.require(0<limit<=450 and keys and len(set(keys.values()))==len(keys),"invalid-pool")
    month=at.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp()
    slots={}
    for alias in keys:
        m.require(alias in m.ALIASES,"invalid-alias")
        slots[alias]=q.capacity(history[alias],at.timestamp(),month)
    # Small trial batches should not repeatedly give the first target to a failing key.
    ranked=sorted(slots,key=lambda a:max((r["at"] for r in history[a] if r["count"]),default=0))
    order=[a for i in range(50) for a in ranked if i<slots[a]][:min(limit,len(tasks))]
    m.require(order,"empty-queue-or-quota")
    rows={a:dict(at=at.timestamp(),end=at.timestamp()+7200,count=order.count(a),
                 targets=[t for k,t in zip(order,tasks) if k==a]) for a in set(order)}
    write(archive,"grants",dict(run=run_id,accounts=rows,hdb_sha=sha))
    actual={a:dict(at=at.timestamp(),count=0,bytes=0) for a in rows}
    result=dict(run=run_id,hdb_sha=sha,accounts=actual,records=[],canonical_ready=0)
    seen=set(prior)
    stopped=set()
    failures=values=0
    try:
        for alias,t in zip(order,tasks):
            row=actual[alias]
            if alias in stopped or row.get("left")==0:continue
            pause(.35)
            now=clock()
            if now.month!=at.month or now-at>=timedelta(minutes=119):break
            rec=dict(target=t,alias=alias,status="hold")
            result["records"].append(rec)
            row["count"]+=1
            size=q.MAX_BODY
            try:
                raw,headers=get(keys[alias],t,now)
                size=len(raw)
                try:
                    proof=q.window(headers,clock().timestamp())
                    if row.get("reset",0)>now.timestamp():
                        m.require(proof["left"]<row["left"] and abs(row["reset"]-proof["reset"])<=120,"quota-drift")
                    row.update(proof)
                except ValueError:
                    stopped.add(alias)
                    raise m.Hold("invalid-headers")
                body=m.parse(raw) if raw else None
                normalized,held=m.normalize(body,t,prior.get(t.get("event_id")))
                rec.update(status="ok" if normalized else "no-usable",normalized=normalized,held=dict(held))
                values+=sum(2*len(v["statistics"]) if "statistics" in v else int(v["event_id"] not in seen) for v in normalized)
                seen.update(v["event_id"] for v in normalized)
                failures=0
            except Exception as exc:
                code=getattr(exc,"code",None)
                rec["reason"]="http-"+str(code) if isinstance(code,int) else "request-failed"
                if code in (401,403,429):
                    try:
                        row.update(q.window(exc.headers,clock().timestamp()))
                    except (AttributeError,ValueError,TypeError):
                        pass
                    row["blocked"]=row.get("reset",0)
                    if row["blocked"]<=now.timestamp():row["blocked"]=now.timestamp()+q.DAY
                    stopped.add(alias)
                if alias not in stopped and "left" in row:row["left"]=max(0,row["left"]-1)
                failures+=1
                print("::warning::HB",alias,rec["reason"])
                if failures>=3:break
            finally:
                row["bytes"]+=size
                row["end"]=clock().timestamp()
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
        extra=os.getenv("HB_HISTORY_DAYS","").split()
        for d in extra:m.route(dict(kind="day",day=d),m.now())
        run(archive,keys,os.environ["GITHUB_RUN_ID"],lambda r:path.write_bytes(m.packed(r)),extra=extra)


if __name__=="__main__":
    try:main()
    except Exception:
        print("::error::HB collection or persistence failed")
        sys.exit(1)
