"""Shared conservative quota journal. Caller supplies an atomic append/CAS store.

No provider access, secrets, scheduler, fallback, model or DB integration.
A committed reservation is always charged; receipts never refund a reservation.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import uuid

CAP = 50
MONTH_CAP = 8_000_000_000
UTC = timezone.utc

class Hold(ValueError):
    pass

def require(ok, reason):
    if not ok:
        raise Hold(reason)

def stamp(s):
    v = datetime.fromisoformat(s)
    require(v.utcoffset() == timedelta(0), "non-utc")
    return v

def fp(provider, key):
    # Private journal only, never log this value or raw key.
    return hashlib.sha256(("blinq-quota-v2:"+provider+"\0"+key).encode()).hexdigest()

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

def next_month(t):
    return t.replace(year=t.year + (t.month == 12), month=t.month % 12 + 1,
                     day=1, hour=0, minute=0, second=0, microsecond=0)

def window(t):
    return t.replace(hour=0, minute=0, second=0, microsecond=0)

def month_window(t):
    return window(t).replace(day=1)

def validate_entitlement(e, key, now):
    required={"provider","account","alias","fingerprint","verified_at","day_reset",
              "month_reset","daily_limit","remaining","month_used_bytes","max_billable_bytes",
              "max_body_bytes","free_hard_limit","independent","no_other_consumer",
              "verified_utc_daily_reset","verified_utc_month_reset","provider_enforced_byte_bound"}
    require(isinstance(e,dict) and set(e) == required, "entitlement-schema")
    require(all(e[k] is True for k in ("free_hard_limit","independent","no_other_consumer",
            "verified_utc_daily_reset","verified_utc_month_reset","provider_enforced_byte_bound")), "entitlement-unverified")
    require(all(isinstance(e[k],str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,80}",e[k])
                for k in ("provider","account","alias")), "account-invalid")
    require(isinstance(key,str) and bool(key.strip()) and e["fingerprint"]==fp(e["provider"],key),
            "key-fingerprint-mismatch")
    require(all(type(e[k]) is int for k in ("daily_limit","remaining","month_used_bytes",
                                          "max_billable_bytes","max_body_bytes")), "entitlement-invalid")
    require(0 < e["daily_limit"] <= CAP and 0 <= e["remaining"] <= e["daily_limit"], "day-limit-invalid")
    require(0 <= e["month_used_bytes"] <= MONTH_CAP and
            0 < e["max_body_bytes"] <= e["max_billable_bytes"] <= MONTH_CAP, "bandwidth-unverified")
    proved=stamp(e["verified_at"])
    require(proved<=now and stamp(e["day_reset"])==window(proved)+timedelta(days=1)
            and stamp(e["month_reset"])==next_month(proved),"reset-proof-invalid")
    return proved

def scope(e):
    return (e["provider"],e["account"],e["alias"],e["fingerprint"])

def target_id(provider,target):
    return hashlib.sha256(canonical([provider,target])).hexdigest()

def account_budget(e,key,now,grants,results,legacy):
    """Reservations charge full grants, regardless of partial completion.
    Provider expected remaining is separately derived from verified receipts.
    Unknown grants quarantine the account/window through proved reset.
    """
    proved=validate_entitlement(e,key,now)
    day=window(now); month=month_window(now)
    day_charged=e["daily_limit"]-e["remaining"] if day==window(proved) else 0
    month_charged=e["month_used_bytes"] if month==month_window(proved) else 0
    rolling=(e['daily_limit']-e['remaining']) if now-proved<timedelta(days=1) else 0
    lower=e["daily_limit"]; expected=e["remaining"] if day==window(proved) else lower
    quarantined=False; seen=False
    for old in legacy:
        if old.get("alias")==e["alias"] or old.get("account")==e["account"]:
            require(old.get("alias")==e["alias"] and old.get("account")==e["account"]
                    and stamp(old["claimed_at"])+timedelta(days=1)<=proved
                    and stamp(old["reset"])<=proved,"legacy-window-unresolved")
    for grant in sorted(grants,key=lambda g:g["at"]):
        require(grant.get("schema")==3,"legacy-grant-unresolved")
        for enrolled in grant["enrolled"]:
            if any(enrolled[k]==e[k] for k in ("account","alias","fingerprint")):
                require(tuple(enrolled[k] for k in ("provider","account","alias","fingerprint"))==scope(e)
                        and enrolled["proof_sha"]==hashlib.sha256(canonical(e)).hexdigest(),"enrollment-changed")
                seen=True
        for a in grant["accounts"]:
            if a["provider"]!=e["provider"]:continue
            if not (a["account"]==e["account"] or a["alias"]==e["alias"] or a["fingerprint"]==e["fingerprint"]):continue
            require(tuple(a[k] for k in ("provider","account","alias","fingerprint"))==scope(e),"account-fingerprint-changed")
            seen=True; start=stamp(grant["at"]); end=stamp(grant["end"])
            require(proved<=start<=now and start<end<=window(start)+timedelta(days=1)
                    and end<=next_month(start),"grant-window-invalid")
            n=len(a["targets"]); charge=a["reserved_bytes"]
            require(type(n) is int and 0<n<=CAP and charge==n*e["max_billable_bytes"]
                    and a["day_reset"]==(window(start)+timedelta(days=1)).isoformat()
                    and a["month_reset"]==next_month(start).isoformat(),"grant-invalid")
            if end>now-timedelta(days=1):rolling+=n
            if month_window(start)==month:month_charged+=charge
            same=window(start)==day
            if same:day_charged+=n
            r=results.get(grant["run"])
            if not isinstance(r,dict):
                if same:quarantined=True
                continue
            require(r.get("schema")==3 and r.get("grant_sha")==hashlib.sha256(canonical(grant)).hexdigest(),"result-grant-mismatch")
            rows=r["accounts"].get(a["alias"])
            all_records=r.get("records")
            grant_aliases={part["alias"] for part in grant["accounts"]}
            require(r.get("hdb_sha")==grant.get("hdb_sha") and set(r["accounts"])==grant_aliases
                    and isinstance(all_records,list) and all(isinstance(rec,dict)
                    and rec.get("alias") in grant_aliases for rec in all_records),"attempt-record-invalid")
            attempted=[rec for rec in all_records if rec["alias"]==a["alias"]]
            require(isinstance(rows,list) and 0<=len(rows)<=len(attempted)<=n
                    and [rec.get("target") for rec in attempted]==a["targets"][:len(attempted)]
                    and all(start<=stamp(rec["attempted_at"])<end for rec in attempted),"attempt-count-or-order-invalid")
            # Verify exact one-to-one attempted record/receipt prefix. A crash
            # after an attempted record but before its receipt is not a clean
            # unattempted tail: hold that account through the verified reset.
            exp=a["expected_remaining"]; cap=a["limit"]; unknown=False
            for i,rec in enumerate(rows):
                require(not unknown and rec["target"]==a["targets"][i] and rec.get("claim_id")==grant["run"]
                        and rec.get("provider")==a["provider"] and rec.get("fingerprint")==a["fingerprint"]
                        and rec.get("day_reset")==a["day_reset"]
                        and stamp(attempted[i]["attempted_at"])<=stamp(rec["captured_at"])<end,"receipt-target-or-scope-invalid")
                if rec["status"]=="uncertain":
                    unknown=True
                else:
                    require(rec["status"]=="confirmed" and type(rec["limit"]) is int
                            and 0<rec["limit"]<=cap and type(rec["remaining"]) is int
                            and rec["remaining"]==min(exp,rec["limit"])-1>=0
                            and stamp(attempted[i]["attempted_at"])<=stamp(rec["captured_at"])<end,"receipt-header-invalid")
                    cap=rec["limit"];exp=rec["remaining"]
            unknown|=len(rows)!=len(attempted)
            lower=min(lower,cap)
            if same:
                expected=min(exp,lower)
                quarantined|=unknown
            else:
                expected=min(expected,lower)
    require(seen or now-proved<=timedelta(minutes=10),"initial-proof-stale")
    return dict(remaining=max(0,min(lower-day_charged,lower-rolling,expected)),
                expected_remaining=expected, limit=lower,
                month_remaining=max(0,MONTH_CAP-month_charged),quarantine=quarantined)

def make_grant(entitlements,keys,now,run_id,targets,history,results,legacy,max_total=5):
    require(isinstance(run_id,str) and re.fullmatch(r"[1-9][0-9]{0,20}",run_id),"run-invalid")
    require(not any(g["run"]==run_id for g in history),"run-already-reserved")
    require(type(max_total) is int and 1<=max_total<=450,"limit-invalid")
    require(0<len(entitlements)<=9,"accounts-invalid")
    aliases=set();ids=set();fps=set(); accounts=[]
    taken={canonical(c["target"]) for c in legacy}
    for g in history:
        require(g.get("schema")==3,"legacy-grant-unresolved")
        for a in g["accounts"]:
            taken.update(canonical(t) for t in a["targets"])
    queue=[]
    for t in targets:
        k=canonical(t)
        if k not in taken:queue.append(t);taken.add(k)
    end=min(now+timedelta(hours=2),window(now)+timedelta(days=1)-timedelta(minutes=2),next_month(now)-timedelta(minutes=2))
    require(end>now+timedelta(minutes=2),"reset-too-close")
    slots=[]
    for e in entitlements:
        alias=e["alias"];key=keys.get(alias)
        require(alias not in aliases and e["account"] not in ids and e["fingerprint"] not in fps,"duplicate-account")
        aliases.add(alias);ids.add(e["account"]);fps.add(e["fingerprint"])
        b=account_budget(e,key,now,history,results,legacy)
        count=0 if b["quarantine"] else min(b["remaining"],b["month_remaining"]//e["max_billable_bytes"],max_total)
        slots.append((e,b,count,[]))
    pos=0
    for i in range(CAP):
        for e,b,count,assigned in slots:
            if i<count and pos<min(max_total,len(queue)):
                assigned.append(queue[pos]);pos+=1
    for e,b,_,assigned in slots:
        if not assigned:continue
        accounts.append(dict(zip(("provider","account","alias","fingerprint"),scope(e)),
                             expected_remaining=b["expected_remaining"],limit=b["limit"],
                             day_reset=(window(now)+timedelta(days=1)).isoformat(),month_reset=next_month(now).isoformat(),
                             reserved_bytes=len(assigned)*e["max_billable_bytes"],targets=assigned))
    require(accounts,"no-budget-or-targets")
    return dict(schema=3,run=run_id,nonce=uuid.uuid4().hex,at=now.isoformat(),end=end.isoformat(),accounts=accounts,
                enrolled=[dict(zip(("provider","account","alias","fingerprint"),scope(e)),proof_sha=hashlib.sha256(canonical(e)).hexdigest()) for e in entitlements])
def header_int(headers,name):
    values=headers.get_all(name)
    require(isinstance(values,list) and len(values)==1 and re.fullmatch(r"[0-9]{1,12}",values[0]),"quota-header-invalid")
    return int(values[0])

def confirmed(claim_id,c,headers,now,body_bytes,max_body_bytes):
    limit=header_int(headers,"x-ratelimit-requests-limit")
    remaining=header_int(headers,"x-ratelimit-requests-remaining")
    reset=header_int(headers,"x-ratelimit-requests-reset")
    # Require explicit epoch or monotonic countdown consistent with the previously proved boundary.
    end=stamp(c["day_reset"]); until=(end-now).total_seconds()
    require(until>0 and (abs(reset-end.timestamp())<=60 or abs(reset-until)<=60),"reset-header-mixed")
    require(0<limit<=c["limit"] and 0<=remaining<limit
            and remaining==min(c["expected_remaining"],limit)-1,"quota-header-mixed")
    require(type(body_bytes) is int and 0<=body_bytes<=max_body_bytes<=c["reserved_bytes"],"body-bound-invalid")
    return dict(schema=2,claim_id=claim_id,provider=c["provider"],fingerprint=c["fingerprint"],
                day_reset=c["day_reset"],status="confirmed",limit=limit,remaining=remaining,
                captured_at=now.isoformat())

def uncertain(claim_id,c,now,reason):
    require(reason in ("timeout","server","auth","rate","headers","body","other"),"invalid-failure")
    return dict(schema=2,claim_id=claim_id,provider=c["provider"],fingerprint=c["fingerprint"],
                day_reset=c["day_reset"],status="uncertain",captured_at=now.isoformat(),reason=reason)
