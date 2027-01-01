import copy
from datetime import datetime,timedelta,timezone
from email.message import Message
import unittest
from unittest.mock import patch

import blinq_quota as q
import hbt_recodex_quota_v2 as runner

T=datetime(2027,1,1,10,tzinfo=timezone.utc)
def entitlement(key="key1",alias="RAPIDAPI_KEY",account="account01",**kw):
    e=dict(provider=runner.PROVIDER,account=account,alias=alias,fingerprint=q.fp(runner.PROVIDER,key),
           verified_at=T.isoformat(),day_reset="2027-01-02T00:00:00+00:00",month_reset="2027-02-01T00:00:00+00:00",
           daily_limit=50,remaining=50,month_used_bytes=0,max_billable_bytes=32000000,max_body_bytes=16000000,
           free_hard_limit=True,independent=True,no_other_consumer=True,verified_utc_daily_reset=True,
           verified_utc_month_reset=True,provider_enforced_byte_bound=True)
    return dict(e,**kw)
def target(n): return {"kind":"day","day":f"2026-12-{n:02}"}
def headers(left=49,limit=50,reset="50400"):
    h=Message()
    for k,v in (("x-ratelimit-requests-limit",str(limit)),("x-ratelimit-requests-remaining",str(left)),
                ("x-ratelimit-requests-reset",reset)):h[k]=v
    return h
class TestQuota(unittest.TestCase):
    def test_initial_entitlement_and_fingerprint(self):
        for e,key,now in [(entitlement(provider_enforced_byte_bound=False),"key1",T),
                         (entitlement(),"wrong",T),(entitlement(),"key1",T+timedelta(minutes=11)),
                         (entitlement(month_used_bytes=q.MONTH_CAP),"key1",T)]:
            with self.assertRaises(q.Hold):q.reserve(e,key,now,"1",target(1),{},{})
    def test_pending_crash_today_reset_tomorrow_and_month(self):
        e=entitlement();cid,c=q.reserve(e,"key1",T,"1",target(1),{},{})
        claims={cid:c}
        with self.assertRaises(q.Hold):q.reserve(e,"key1",T,"2",target(2),claims,{})
        tomorrow=T+timedelta(days=1)
        b=q.budget(e,"key1",tomorrow,claims,{})
        self.assertEqual((b["remaining"],b["month_remaining"],b["quarantine"]),(50,q.MONTH_CAP-e["max_billable_bytes"],False))
        with self.assertRaisesRegex(q.Hold,"target-already-reserved"):
            q.reserve(e,"key1",tomorrow,"2",target(1),claims,{})
        feb=T+timedelta(days=31)
        self.assertEqual(q.budget(e,"key1",feb,claims,{})["month_remaining"],q.MONTH_CAP)
    def test_lower_header_and_mixed_header(self):
        e=entitlement();cid,c=q.reserve(e,"key1",T,"1",target(1),{},{})
        r=q.confirmed(cid,c,headers(29,30),T,500,e["max_body_bytes"])
        b=q.budget(e,"key1",T,{cid:c},{cid:r})
        self.assertEqual((b["limit"],b["remaining"]),(30,29))
        self.assertEqual(q.budget(e,"key1",T+timedelta(days=1),{cid:c},{cid:r})["limit"],30)
        for h in (headers(48),headers(reset="1"),Message()):
            with self.assertRaises(q.Hold):q.confirmed(cid,c,h,T,1,e["max_body_bytes"])
        h=headers();h["x-ratelimit-requests-limit"]="50"
        with self.assertRaises(q.Hold):q.confirmed(cid,c,h,T,1,e["max_body_bytes"])
        with self.assertRaises(q.Hold):q.confirmed(cid,c,headers(),T,e["max_body_bytes"]+1,e["max_body_bytes"])
    def test_boundary_and_legacy_no_duplicate(self):
        e=entitlement(day_reset="2027-01-02T00:00:00+00:00")
        old={"schema":1,"alias":e["alias"],"account":e["account"],"target":target(1),
             "claimed_at":"2026-12-31T10:00:00+00:00","reset":"2027-01-01T00:00:00+00:00"}
        with self.assertRaisesRegex(q.Hold,"target-already-reserved"):
            q.reserve(e,"key1",T,"1",target(1),{"old":old},{})
        with self.assertRaises(q.Hold):q.reserve(entitlement(verified_at="2027-01-01T23:59:00+00:00"),"key1",
            datetime(2027,1,1,23,59,tzinfo=timezone.utc),"1",target(2),{},{})
    def test_simultaneous_cas_loser_cannot_reserve_again(self):
        e=entitlement();cid,c=q.reserve(e,"key1",T,"1",target(1),{},{})
        # The real adapter's append enforces remote branch CAS and no force push.
        # Once the winner's claim is committed, loser sees unmatched reservation.
        with self.assertRaises(q.Hold):q.reserve(e,"key1",T,"2",target(2),{cid:c},{})
    def test_mixed_account_and_fingerprint(self):
        e=entitlement();cid,c=q.reserve(e,"key1",T,"1",target(1),{},{})
        other=entitlement(key="key2")
        with self.assertRaisesRegex(q.Hold,"account-fingerprint-changed"):
            q.budget(other,"key2",T,{cid:c},{})
class FakeArchive:
    def __init__(self):self.claims={};self.receipts={}
    def records(self):return self.claims,self.receipts
    def remote_sha(self,branch):return "a"*40
    def hdb_index(self,sha):return {}
    def reserve_quota(self,e,key,t,run,target):
        cid,c=q.reserve(e,key,t,run,target,self.claims,runner.quota_receipts(self.receipts))
        self.claims[cid]=c
        return cid,c
    def save(self,cid,packet):self.receipts[cid]=packet
def plan():
    return dict(accounts=[{"entitlement":entitlement(alias="RAPIDAPI_KEY",account="account01"),"max_calls":3},
                           {"entitlement":entitlement(key="key2",alias="RAPIDAPI_KEY_B",account="account02"),"max_calls":2}],
                max_total=5,mode="history",allow_lineups=False,extra_history_days=[],run_id="1")
class TestRunner(unittest.TestCase):
    def test_timeout_quarantines_only_assigned_account(self):
        a=FakeArchive();calls=[]
        def get(key,target,e,clock):
            calls.append((key,target))
            if key=="key1":raise runner.TransportFailure("timeout")
            return {},b"{}",headers(50-sum(k=="key2" for k,_ in calls))
        with patch.object(runner.old,"make_queue",return_value=[target(i) for i in range(1,6)]),patch.object(runner.m,"normalize",return_value=([],{})):
            r=runner.run(plan(),{"RAPIDAPI_KEY":"key1","RAPIDAPI_KEY_B":"key2"},a,get=get,clock=lambda:T,pause=lambda _:None)
        self.assertEqual([x[1] for x in calls],[target(1),target(4),target(5)])
        self.assertEqual((r["reserved"],r["uncertain"],r["confirmed"]),(3,1,2))
    def test_proven_server_failures_stop_after_three(self):
        a=FakeArchive();calls=[]
        def get(key,target,e,clock):
            calls.append((key,target));raise runner.TransportFailure("server",headers(50-sum(k==key for k,_ in calls)))
        with patch.object(runner.old,"make_queue",return_value=[target(i) for i in range(1,6)]):
            r=runner.run(plan(),{"RAPIDAPI_KEY":"key1","RAPIDAPI_KEY_B":"key2"},a,get=get,clock=lambda:T,pause=lambda _:None)
        self.assertEqual(len(calls),3);self.assertEqual(r["confirmed"],3);self.assertTrue(r["stopped_after_three"])
    def test_cas_conflict_before_transport(self):
        a=FakeArchive()
        def conflict(*_):raise runner.m.Hold("state-advanced")
        a.reserve_quota=conflict
        with patch.object(runner.old,"make_queue",return_value=[target(1)]):
            with self.assertRaises(runner.m.Hold):
                runner.run(plan(),{"RAPIDAPI_KEY":"key1","RAPIDAPI_KEY_B":"key2"},a,
                           get=lambda *_:self.fail("transport after CAS conflict"),clock=lambda:T,pause=lambda _:None)

    def test_claim_digest_matches_private_journal(self):
        e=entitlement();cid,c=q.reserve(e,"key1",T,"1",target(1),{},{})
        import hashlib
        self.assertEqual(cid,hashlib.sha256(runner.m.packed(c)).hexdigest())

    def test_auth_and_rate_no_fallback(self):
        for reason in ("auth","rate"):
            a=FakeArchive();calls=[]
            def get(key,target,e,clock):
                calls.append((key,target));raise runner.TransportFailure(reason)
            with patch.object(runner.old,"make_queue",return_value=[target(i) for i in range(1,6)]):
                runner.run(plan(),{"RAPIDAPI_KEY":"key1","RAPIDAPI_KEY_B":"key2"},a,get=get,clock=lambda:T,pause=lambda _:None)
            self.assertEqual([x[1] for x in calls],[target(1),target(4)])
if __name__=="__main__":unittest.main()
