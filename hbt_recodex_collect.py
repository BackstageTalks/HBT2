"""Default-off, batch-reserved HB research collection."""
from collections import Counter, defaultdict
from datetime import timedelta, date
import hashlib, json, os, re, sys, tempfile, time
from pathlib import Path
import hbt_recodex_pilot as m

import blinq_quota as q

TRIAL_DAY = "2025-10-04"
TRIAL_APPROVAL = "RECODEX HB CATEGORY PILOT 3 FREE VERIFIED"
COUNTRY = dict(de="Germany", no="Norway", pl="Poland", pt="Portugal",
               ch="Switzerland", hu="Hungary", cz="Czech Republic", sk="Slovakia",
               at="Austria", si="Slovenia", ro="Romania", hr="Croatia",
               fr="France", se="Sweden", dk="Denmark", es="Spain", ru="Russia",
               nl="Netherlands", ua="Ukraine")
COUNTRY["is"] = "Iceland"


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
    # Separate owner-approved pilot only: exact free-plan entitlement and at least
    # 1 GB verified unmetered headroom must be confirmed before dispatch.
    free=env.get("HB_FREE_HEADROOM_BYTES","")
    bound=env.get("HB_MAX_BILLABLE_BYTES","")
    m.require(free.isascii() and free.isdigit() and len(free)<=11 and 1_000_000_000<=int(free)<=10_240_000_000
              and bound.isascii() and bound.isdigit() and len(bound)<=8 and 0<int(bound)<=q.MAX_BODY,"bandwidth-unverified")
    m.require(env.get("GITHUB_REPOSITORY")==m.CODE_REPO and env.get("GITHUB_REF")=="refs/heads/main"
              and env.get("GITHUB_EVENT_NAME")=="workflow_dispatch"
              and env.get("GITHUB_RUN_ATTEMPT")=="1" and env.get("HBT_RECODEX_COLLECTION_ENABLED")=="on"
              and env.get("HBT_RECODEX_PILOT_ENABLED")!="on"
              and env.get("HB_HISTORY_DAYS")==TRIAL_DAY
              and env.get("HB_COLLECTION_APPROVAL")==TRIAL_APPROVAL,"disabled")


def fetch(key,target,at):
    url=m.BASE+m.route(target,at)
    req=m.Request(url,headers={"X-RapidAPI-Key":key,"X-RapidAPI-Host":m.HOST,"Accept":"application/json","Accept-Encoding":"identity"})
    with m.build_opener(m.ProxyHandler({}),m.NoRedirect()).open(req,timeout=30) as res:
        m.require(res.geturl()==url and res.code in (200,204),"bad-response")
        m.require(res.headers.get("Content-Encoding","identity").lower()=="identity","encoding")
        sizes=res.headers.get_all("Content-Length",[])
        m.require(not sizes or len(sizes)==1 and sizes[0].isdigit() and int(sizes[0])<=m.MAX_BYTES,"oversize")
        raw=res.read(q.MAX_BODY)
        m.require(len(raw)<=m.MAX_BYTES and (not sizes or len(raw)==int(sizes[0])),"oversize")
        return raw,res.headers


def category_index(index,records,category_id):
    """Only the exact persisted provider country binding, never another league."""
    names=[c.get("name") for r in records if r.get("target")=={"kind":"categories"} and r.get("status")=="ok"
           for c in r.get("normalized",[]) if c.get("category_id")==category_id]
    m.require(len(names)==1,"category-binding-unproved")
    countries=[country for country in COUNTRY.values() if m.norm(country)==m.norm(names[0])]
    m.require(len(countries)==1,"category-country-unproved")
    return {k:rows for k,rows in index.items() if len(rows)==1 and
            COUNTRY.get(rows[0].get("league","").split("-")[0])==countries[0]}


def queue(index,records,at,extra=()):
    """One deterministic next target; a received empty result is terminal."""
    m.require(list(extra)==[TRIAL_DAY] and m.day(TRIAL_DAY)<at.date(),"unapproved-trial-day")
    day=m.day(TRIAL_DAY)
    attempted={target_key(r["target"]) for r in records}
    pool=native_pool(dict(enumerate(records)))
    prior={v["event_id"]:v for v in pool}
    counts=Counter()
    for (start,home,away),rows in index.items():
        if start.date()!=day or len(rows)!=1:continue
        row=rows[0]
        country=COUNTRY.get(row.get("league","").split("-")[0])
        if country and not row.get("held") and m.score(row.get("score")) is not None:
            counts[country]+=1
    if not counts:return [],prior
    discovery={"kind":"categories"}
    previous=[r for r in records if r["target"]==discovery]
    if not previous:return [discovery],prior
    if len(previous)!=1 or previous[0]["status"]!="ok":return [],prior
    categories=previous[0].get("normalized",[])
    mapped={}
    for country in counts:
        entries=[r["category_id"] for r in categories if m.norm(r.get("name"))==m.norm(country) and m.native(r.get("category_id"))]
        if len(entries)==1:mapped[country]=entries[0]
    if not mapped:return [],prior
    country=sorted(mapped,key=lambda c:(-counts[c],c))[0]
    category={"kind":"category","category":mapped[country],"day":TRIAL_DAY}
    prior_categories=[r for r in records if r["target"].get("kind")=="category" and r["target"].get("day")==TRIAL_DAY]
    if any(r["target"]!=category for r in prior_categories):return [],prior
    category_records=[r for r in records if r["target"]==category]
    if not category_records:return [category],prior
    if len(category_records)!=1 or category_records[0]["status"]!="ok":return [],prior
    scoped=[v for v in category_records[0].get("normalized",[]) if v.get("category_id")==mapped[country]]
    scoped_index={k:rows for k,rows in index.items() if len(rows)==1 and COUNTRY.get(rows[0].get("league","").split("-")[0])==country}
    details=[t for t in candidate_details(scoped,scoped_index,at,"trial",False)
             if t["kind"]=="detail" and t["event_id"] in prior and target_key(t) not in attempted]
    # At most one optional detail, only when source-native, ordered HDB identity
    # and result agree and the HDB halves are genuinely missing. No statistics.
    if any(r["target"]["kind"]=="detail" and r["target"].get("event_id") in {v["event_id"] for v in scoped} for r in records):
        return [],prior
    return details[:1],prior


def ledger(archive):
    history=defaultdict(list)
    records=list(archive.load("receipts"))
    for c in archive.load("claims"):
        history[c["alias"]].append(dict(at=m.dt(c["claimed_at"]).timestamp(),count=1))
    rr=list(archive.load("results"));grants=list(archive.load("grants"))
    results={r["run"]:r for r in rr}
    m.require(len(results)==len(rr) and len({g["run"] for g in grants})==len(grants)
              and set(results)<={g["run"] for g in grants},"invalid-ledger")
    for grant in grants:
        result=results.get(grant["run"])
        if result:
            m.require(result.get("hdb_sha")==grant.get("hdb_sha") and set(result["accounts"])==set(grant["accounts"])
                      and all(r.get("alias") in grant["accounts"] for r in result["records"]),"invalid-result")
        for alias,row in grant["accounts"].items():
            targets=row["targets"]
            # Legacy #26 records remain readable, but a lost/malformed outcome
            # conservatively consumes the entire reservation and is never reused.
            actual=result["accounts"][alias] if result else {}
            attempted=[r for r in result["records"] if r.get("alias")==alias] if result else []
            receipts=actual.get("receipts")
            valid=(result is not None and type(actual.get("count")) is int
                   and 0<=actual["count"]<=row["count"] and actual["count"]==len(attempted)
                   and [target_key(r["target"]) for r in attempted]==[target_key(t) for t in targets[:len(attempted)]])
            if valid and result.get("schema")==2:
                valid=(isinstance(receipts,list) and len(receipts)==len(attempted)
                       and result.get("grant_sha")==hashlib.sha256(m.packed(grant)).hexdigest()
                       and all(x.get("target")==a["target"] and x.get("attempted_at")==a.get("attempted_at")
                               and x.get("status") in ("confirmed","denied","uncertain")
                               for x,a in zip(receipts,attempted)))
                if valid and any(x["status"]=="uncertain" for x in receipts):
                    valid=False
            legacy_confirmed=(not result or result.get("schema")!=2) and valid and bool(attempted) and all(r.get("status") in ("ok","no-usable") for r in attempted) and type(actual.get("left")) is int and 0<=actual["left"]<q.CAP and actual["left"]+actual["count"]<=q.CAP and isinstance(actual.get("reset"),(int,float)) and actual["at"]<actual["reset"]<=actual["end"]+q.DAY
            if valid and result.get("schema")!=2 and any(r.get("status")=="hold" for r in attempted) and not actual.get("blocked"):
                valid=False
            if valid:
                actual=dict(actual)
                actual["complete"]=True
                actual["verified_window"]=bool(legacy_confirmed or receipts and all(x["status"]=="confirmed" for x in receipts))
                history[alias].append(actual)
                records.extend(attempted)
            else:
                history[alias].append(dict(row,blocked=row["end"]+q.DAY))
                records.extend(dict(target=t,status="lost") for t in targets)
    return history,records


def write(archive,folder,value):
    raw=m.packed(value)
    archive.append(m.ROOT/folder/(hashlib.sha256(raw).hexdigest()+".json"),raw)


def run(archive,keys,run_id,save,get=fetch,clock=m.now,pause=time.sleep,limit=5,extra=()):
    at=clock()
    sha=archive.remote_sha("hbt-state")
    index=archive.hdb_index(sha)
    # This is deliberately one already-tested alias; the other eight require
    # independent entitlement and billing proof before a later rollout.
    m.require(0<limit<=5 and set(keys)=={m.ALIASES[0]} and bool(keys[m.ALIASES[0]]),"invalid-pool")
    alias=m.ALIASES[0]
    values=attempts=failures=source_rows=0
    last=None
    for stage in range(min(limit,3)):
        now=clock()
        history,records=ledger(archive)
        tasks,prior=queue(index,records,now,extra)
        if not tasks:break
        month=now.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp()
        combined=[r for rows in history.values() for r in rows]
        # Five-call trial cap shared across aliases, pessimistically debit all
        # active reservations. No inference that different keys are independent.
        trial_remaining=q.capacity(combined,now.timestamp(),month)
        day_debits=sum(r["count"] for r in combined if q.active_debit(r,now.timestamp()))
        if not trial_remaining or day_debits>=5:break
        if now.month!=at.month or now-at>=timedelta(minutes=119):break
        target=tasks[0]
        m.route(target,now) # reject obsolete routes before durable reservation
        rid=f"{run_id}:{stage}"
        row=dict(at=now.timestamp(),end=now.timestamp()+7200,count=1,targets=[target])
        grant=dict(run=rid,accounts={alias:row},hdb_sha=sha)
        m.require(archive.remote_sha("hbt-state")==sha,"hdb-pin-changed")
        write(archive,"grants",grant)  # exclusive normal fast-forward+readback before GET
        actual=dict(at=now.timestamp(),count=1,bytes=q.MAX_BODY,receipts=[])
        rec=dict(target=target,alias=alias,status="hold",attempted_at=m.iso(now))
        result=dict(schema=2,run=rid,hdb_sha=sha,grant_sha=hashlib.sha256(m.packed(grant)).hexdigest(),accounts={alias:actual},records=[rec],canonical_ready=0)
        receipt=dict(target=target,attempted_at=rec["attempted_at"],status="uncertain")
        stop=False
        try:
            pause(.35)
            raw,headers=get(keys[alias],target,now)
            proof=q.window(headers,clock().timestamp())
            # Within a known window the next charged call must decrement by
            # exactly one; reject ambiguous gateway/account scope.
            previous=[r for r in history[alias] if r.get("reset",0)>now.timestamp() and "left" in r]
            if previous:
                m.require(proof["left"]==min(r["left"] for r in previous)-1 and all(abs(r["reset"]-proof["reset"])<=120 for r in previous),"quota-drift")
            actual.update(proof)
            receipt["status"]="confirmed"
            # Reserve the full bounded body even for empty results; real
            # provider billing/metering is separately reviewed before activation.
            body=m.parse(raw) if raw else None
            normalized,held=m.normalize(body,target,prior.get(target.get("event_id")))
            rec.update(status="ok" if normalized else "no-usable",normalized=normalized,held=dict(held))
            if target["kind"]!="categories":
                source_rows+=len(normalized)
                category_id=target["category"] if target["kind"]=="category" else prior[target["event_id"]]["category_id"]
                comparison,cells=m.comparison(normalized,category_index(index,records,category_id))
                rec.update(comparison=comparison,candidate_missing_half_fields=cells)
                values+=cells
            failures=0
            if not normalized:stop=True
        except Exception as exc:
            code=getattr(exc,"code",None)
            rec["reason"]="http-"+str(code) if isinstance(code,int) else "request-failed"
            if code in (401,403,429):
                receipt["status"]="denied"
                try:actual.update(q.window(exc.headers,clock().timestamp()))
                except (AttributeError,ValueError,TypeError):pass
                actual["blocked"]=actual.get("reset",0)
                if actual["blocked"]<=now.timestamp():actual["blocked"]=now.timestamp()+q.DAY
            else:
                # A 5xx or timeout is a transport failure, unlike auth/quota
                # denial; the ambiguous account is stopped, not reallocated.
                if isinstance(exc,(TimeoutError,OSError)) or isinstance(code,int) and 500<=code<=599:
                    failures+=1
                actual["blocked"]=now.timestamp()+q.DAY
            stop=True
            print("::warning::HB",alias,rec["reason"])
        finally:
            # Result is durable before discovering/allocating another target.
            actual["receipts"].append(receipt)
            actual["end"]=clock().timestamp()
            save(result)
        attempts+=1
        last=result
        if stop or failures>=3:break
    print(json.dumps(dict(attempts=attempts,source_row_observations=source_rows,candidate_missing_half_fields=values,
                          candidate_fields_per_call=values/max(1,attempts),canonical_ready=0)))
    # Empty confirmed response is an honest zero-yield success; uncertain
    # transport is visible as HOLD in the durable ledger.
    m.require(failures<3 and not (last and last["accounts"][alias]["receipts"][0]["status"]=="uncertain"),"circuit-or-quarantine")
    return last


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
        keys={m.ALIASES[0]:os.environ.get(m.ALIASES[0],"").strip()}
        extra=os.getenv("HB_HISTORY_DAYS","").split()
        def save(result):
            path.write_bytes(m.packed(result))
            write(archive,"results",result)
        run(archive,keys,os.environ["GITHUB_RUN_ID"],save,extra=extra)


if __name__=="__main__":
    try:main()
    except Exception:
        print("::error::HB collection or persistence failed")
        sys.exit(1)
