"""Shared conservative quota journal. Caller supplies an atomic append/CAS store.

No provider access, secrets, scheduler, fallback, model or DB integration.
A committed reservation is always charged; receipts never refund a reservation.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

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

def budget(e,key,now,claims,receipts):
    proved=validate_entitlement(e,key,now)
    day=window(now); month=month_window(now)
    prior=[c for c in claims.values() if c.get("provider")==e["provider"] and
           c.get("account")==e["account"] and c.get("fingerprint")==e["fingerprint"]]
    require(bool(prior) or now-proved<=timedelta(minutes=10),"initial-proof-stale")
    day_used=e["daily_limit"]-e["remaining"] if day==window(proved) else 0
    month_used=e["month_used_bytes"] if month==month_window(proved) else 0
    lower=e["daily_limit"]; quarantine=False; last=None
    for claim_id,c in sorted(claims.items(), key=lambda x:x[1].get("claimed_at","")):
        if c.get("provider")!=e["provider"]:
            # Legacy HB claims have no provider member; same alias/account cannot be ignored.
            if c.get("provider") is None and (c.get("alias")==e["alias"] or c.get("account")==e["account"]):
                require(stamp(c["claimed_at"])<proved and stamp(c["reset"])<=proved,
                        "legacy-claim-window-unresolved")
            continue
        if not (c.get("account")==e["account"] or c.get("alias")==e["alias"]
                or c.get("fingerprint")==e["fingerprint"]):
            continue
        require(tuple(c.get(k) for k in ("provider","account","alias","fingerprint"))==scope(e),
                "account-fingerprint-changed")
        start=stamp(c["claimed_at"])
        require(start<=now and c.get("schema")==2 and type(c.get("reserved_bytes")) is int
                and c["reserved_bytes"]>0 and stamp(c["day_reset"])==window(start)+timedelta(days=1)
                and stamp(c["month_reset"])==next_month(start),"claim-invalid")
        # A fresh entitlement is never allowed to erase same-window reservations.
        require(start>=proved or (window(start)<window(proved) and month_window(start)<month_window(proved)),
                "entitlement-overlaps-claims")
        if month_window(start)==month:
            month_used+=c["reserved_bytes"]
        r=receipts.get(claim_id)
        if window(start)!=day:
            if isinstance(r,dict) and r.get("status")=="confirmed":
                require(r.get("claim_id")==claim_id and r.get("fingerprint")==e["fingerprint"]
                        and r.get("provider")==e["provider"] and r.get("day_reset")==c["day_reset"]
                        and type(r.get("limit")) is int and 0<r["limit"]<=min(lower,c["limit"])
                        and type(r.get("remaining")) is int and r["remaining"]==min(c["expected_remaining"],r["limit"])-1
                        and start<=stamp(r["captured_at"])<stamp(c["day_reset"]),"receipt-scope-invalid")
                lower=r["limit"]
            continue
        day_used+=1
        if not isinstance(r,dict) or r.get("claim_id")!=claim_id or r.get("status")!="confirmed":
            quarantine=True
            continue
        require(r.get("fingerprint")==e["fingerprint"] and r.get("provider")==e["provider"]
                and r.get("day_reset")==c["day_reset"],"receipt-scope-invalid")
        require(type(r.get("limit")) is int and 0<r["limit"]<=lower
                and type(r.get("remaining")) is int and r["remaining"]==min(c["expected_remaining"],r["limit"])-1
                and 0<=r["remaining"]<r["limit"] and start<=stamp(r["captured_at"])<stamp(c["day_reset"]),"receipt-limit-invalid")
        lower=r["limit"]
        last=r["remaining"] if last is None else min(last,r["remaining"])
    # Lower limit headers are authoritative; never borrow from another scope.
    remaining=max(0,min(lower-day_used,last if last is not None else lower-day_used))
    return dict(remaining=remaining,month_remaining=max(0,MONTH_CAP-month_used),
                day_reset=(day+timedelta(days=1)).isoformat(),month_reset=next_month(now).isoformat(),
                limit=lower,quarantine=quarantine)

def reserve(e,key,now,run_id,target,claims,receipts):
    b=budget(e,key,now,claims,receipts)
    require(not b["quarantine"] and b["remaining"]>0,"account-quarantined-or-empty")
    require(b["month_remaining"]>=e["max_billable_bytes"],"bandwidth-exhausted")
    require(now+timedelta(minutes=2)<stamp(b["day_reset"]) and now+timedelta(minutes=2)<stamp(b["month_reset"]),"reset-too-close")
    tid=target_id(e["provider"],target)
    require(not any(c.get("target_id")==tid or (c.get("provider") in (None,e["provider"]) and c.get("target")==target)
                    for c in claims.values()),"target-already-reserved")
    require(isinstance(run_id,str) and re.fullmatch(r"[1-9][0-9]{0,20}",run_id),"run-invalid")
    claim=dict(schema=2,provider=e["provider"],account=e["account"],alias=e["alias"],fingerprint=e["fingerprint"],
               claimed_at=now.isoformat(),day_reset=b["day_reset"],month_reset=b["month_reset"],
               run_id=run_id,target=target,target_id=tid,reserved_bytes=e["max_billable_bytes"],
               expected_remaining=b["remaining"],limit=b["limit"])
    return hashlib.sha256(canonical(claim)+b"\n").hexdigest(),claim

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
