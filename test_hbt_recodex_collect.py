import copy, hashlib, unittest
from datetime import datetime, timedelta, timezone
import hbt_recodex_pilot as m
import hbt_recodex_collect as b
T=datetime(2027,1,1,10,tzinfo=timezone.utc)
def gap(day=29,home="alpha",away="beta"):
    return ((datetime(2026,12,day,19,tzinfo=timezone.utc),home,away),
       [{"held":False,"score":"34-24","first":"","second":""}])
def v(day=29,event=111):
    return {"event_id":event,"competition_id":10,"category_id":20,"home_id":21,"away_id":22,
            "home":"Alpha","away":"Beta","start_utc":datetime(2026,12,day,19,tzinfo=timezone.utc).isoformat(),
            "final":[34,24],"first":None,"second":None,"canonical_id":None}
from unittest.mock import patch
import blinq_quota as q
A,B=m.ALIASES[:2]
class Archive:
    def __init__(self):
        self.data={}
        self.sha="a"*40
    def load(self,k):return self.data.get(k,[])
    def append(self,path,data):self.data.setdefault(path.parent.name,[]).append(m.parse(data))
    def remote_sha(self,k):return self.sha
    def hdb_index(self,k):
        assert k==self.sha
        return dict([gap()])

from email.message import Message
def entitlement(key="a",alias=A,account="accountA",**kw):
    return dict(dict(provider="recodex-handball",account=account,alias=alias,fingerprint=q.fp("recodex-handball",key),
      verified_at=T.isoformat(),day_reset="2027-01-02T00:00:00+00:00",month_reset="2027-02-01T00:00:00+00:00",
      daily_limit=50,remaining=50,month_used_bytes=0,max_billable_bytes=32000000,max_body_bytes=16000000,
      free_hard_limit=True,independent=True,no_other_consumer=True,verified_utc_daily_reset=True,
      verified_utc_month_reset=True,provider_enforced_byte_bound=True),**kw)
def headers(left=49,limit=50,reset="50400"):
    h=Message()
    for k,v in (("x-ratelimit-requests-limit",str(limit)),("x-ratelimit-requests-remaining",str(left)),
                ("x-ratelimit-requests-reset",reset)):h[k]=v
    return h
def plan(two=False):
    return dict(accounts=[entitlement()]+([entitlement("b",B,"accountB")] if two else []),max_total=5)
def target(n):return dict(kind="day",day="2026-12-%02d"%n)
def budget(a,at=T,e=None):
    g,r,l,_=b.ledger(a)
    return q.account_budget(e or entitlement(),"a",at,g,r,l)
class Tests(unittest.TestCase):
    def setUp(self):self.a=Archive()
    def execute(self,at=T,two=False,fail=None,run="1",left=50,limit=50,extra=None):
        calls=[]
        counters={"a":left,"b":50}
        def get(key,t,now,e):
            calls.append((key,t))
            if key=="a" and fail:raise fail
            counters[key]-=1
            return b"{}",headers(counters[key],limit if key=="a" else 50,
                                str(int((q.window(now)+timedelta(days=1)-now).total_seconds())))
        self.calls=calls
        with patch.object(m,"normalize",return_value=([v(event=111+at.day)],{})):
            return b.run(self.a,{A:"a",**({B:"b"} if two else {})},run,plan(two),
                         lambda r:b.write(self.a,"results",r),get,lambda:at,lambda _:None,
                         extra=extra or ["2026-12-25","2026-12-26","2026-12-27"])
    def test_timeout_quarantine_account_and_next_day_distinct(self):
        r=self.execute(two=True,fail=TimeoutError())
        self.assertTrue(budget(self.a)["quarantine"])
        self.assertEqual(len([c for c in self.calls if c[0]=="a"]),1)
        self.assertEqual(len([c for c in self.calls if c[0]=="b"]),2)
        old={b.target_key(t) for a in self.a.data["grants"][0]["accounts"] for t in a["targets"]}
        self.execute(T+timedelta(days=1),run="2",extra=["2026-12-27","2026-12-28"])
        self.assertFalse(any(b.target_key(t) in old for _,t in self.calls))
    def test_429_no_fallback(self):
        self.execute(two=True,fail=m.HTTPError("url",429,"",{},None))
        self.assertTrue(budget(self.a)["quarantine"])
        self.assertEqual(len([c for c in self.calls if c[0]=="a"]),1)
    def test_race_before_get(self):
        def conflict(*_):raise RuntimeError("CAS")
        self.a.append=conflict
        with self.assertRaises(RuntimeError):self.execute()
        self.assertEqual(self.calls,[])
    def test_crash_and_month(self):
        g=q.make_grant([entitlement()],{A:"a"},T,"1",[target(1)],[],{},[])
        b.write(self.a,"grants",g)
        self.assertTrue(budget(self.a)["quarantine"])
        nxt=budget(self.a,T+timedelta(days=1))
        self.assertFalse(nxt["quarantine"])
        self.assertEqual(nxt["month_remaining"],q.MONTH_CAP-entitlement()["max_billable_bytes"])
        self.assertEqual(budget(self.a,T+timedelta(days=31))["month_remaining"],q.MONTH_CAP)
    def test_lower_header_and_quota(self):
        self.execute(limit=30,left=30)
        self.assertEqual(budget(self.a)["limit"],30)
        self.assertEqual(budget(self.a,T+timedelta(days=1))["limit"],30)
        self.assertEqual(budget(self.a)["remaining"],26)
    def test_initial_proof_and_fingerprint(self):
        for e,when in [(entitlement(provider_enforced_byte_bound=False),T),(entitlement(key="wrong"),T),
                       (entitlement(),T+timedelta(minutes=11))]:
            with self.assertRaises(q.Hold):q.make_grant([e],{A:"a"},when,"1",[target(1)],[],{},[])
        e=entitlement(month_used_bytes=q.MONTH_CAP)
        with self.assertRaises(q.Hold):q.make_grant([e],{A:"a"},T,"1",[target(1)],[],{},[])
    def test_duplicate_account(self):
        with self.assertRaises(q.Hold):q.make_grant([entitlement(),entitlement("b",B,"accountA")],{A:"a",B:"b"},T,"1",[target(1)],[],{},[])
    def test_proven_5xx_three(self):
        calls=[]
        def get(key,t,now,e):
            calls.append(t)
            raise m.HTTPError("url",503,"",headers(50-len(calls)),None)
        with self.assertRaises(m.Hold):
            b.run(self.a,{A:"a"},"1",plan(),lambda r:b.write(self.a,"results",r),get,lambda:T,lambda _:None,
                  extra=["2026-12-25","2026-12-26","2026-12-27"])
        self.assertEqual(len(calls),3)
        self.assertFalse(budget(self.a)["quarantine"])
    def test_missing_header_quarantines(self):
        with self.assertRaises(m.Hold):
            b.run(self.a,{A:"a"},"1",plan(),lambda r:b.write(self.a,"results",r),
                  lambda *_:(b"{}",Message()),lambda:T,lambda _:None,extra=["2026-12-25"])
        self.assertTrue(budget(self.a)["quarantine"])
    def test_gate_requires_exact_sha_and_entitlement_digest(self):
        env=dict(GITHUB_REPOSITORY=m.CODE_REPO,GITHUB_REF="refs/heads/main",GITHUB_EVENT_NAME="schedule",
                 GITHUB_RUN_ATTEMPT="1",HBT_RECODEX_COLLECTION_ENABLED="on",GITHUB_SHA="a"*40)
        with self.assertRaises(m.Hold):b.gate(env)
        env.update(HBT_RECODEX_COLLECTION_APPROVED_SHA="a"*40,HBT_RECODEX_COLLECTION_PLAN_SHA="b"*64)
        b.gate(env)
        with self.assertRaises(m.Hold):b.config(b"{}",{},env,T)
    def test_bootstrap_only_on_confirmed_absence(self):
        from unittest.mock import Mock
        archive=object.__new__(m.Archive)
        archive.git=Mock(return_value=b"present")
        archive.bootstrap_if_absent()
        self.assertEqual(archive.git.call_count,1)
        archive.git=Mock(side_effect=RuntimeError())
        with self.assertRaises(RuntimeError):archive.bootstrap_if_absent()
        self.assertEqual(archive.git.call_count,1)
        archive.git=Mock(return_value=b"")
        archive.bootstrap_if_absent()
        self.assertEqual(archive.git.call_args.args,("push","-q","origin","HEAD:refs/heads/"+m.STATE_BRANCH))
    def test_idle_entitlement_enrollment_and_concurrent_nonce(self):
        e=entitlement();f=entitlement("b",B,"accountB")
        g=q.make_grant([e,f],{A:"a",B:"b"},T,"1",[target(1)],[],{},[])
        competing=q.make_grant([e,f],{A:"a",B:"b"},T,"1",[target(1)],[],{},[])
        self.assertNotEqual(g["nonce"],competing["nonce"])
        self.assertEqual(len(g["accounts"]),1)
        later=T+timedelta(days=1,minutes=11)
        self.assertEqual(q.account_budget(f,"b",later,[g],{},[])["remaining"],50)
        with self.assertRaises(q.Hold):
            q.make_grant([e,f],{A:"a",B:"b"},later,"1",[target(2)],[g],{},[])
    def test_mixed_headers_and_body_bounds(self):
        e=entitlement()
        c=dict(e,limit=50,expected_remaining=50,reserved_bytes=e["max_billable_bytes"])
        for h in (headers(48),headers(reset="1")):
            with self.assertRaises(q.Hold):q.confirmed("1",c,h,T,1,e["max_body_bytes"])
        h=headers();h["x-ratelimit-requests-limit"]="50"
        with self.assertRaises(q.Hold):q.confirmed("1",c,h,T,1,e["max_body_bytes"])
        with self.assertRaises(q.Hold):q.confirmed("1",c,headers(),T,e["max_body_bytes"]+1,e["max_body_bytes"])
    def test_interrupt_after_attempt_record_quarantines_through_reset(self):
        calls=[]
        def interrupted(*args):
            calls.append(args[1]);raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            b.run(self.a,{A:"a"},"1",plan(),lambda r:b.write(self.a,"results",r),interrupted,lambda:T,lambda _:None)
        self.assertEqual(len(calls),1)
        self.assertEqual(len(self.a.data["results"][0]["records"]),1)
        self.assertEqual(self.a.data["results"][0]["accounts"][A],[])
        self.assertTrue(budget(self.a)["quarantine"])
        with self.assertRaises(q.Hold):
            b.run(self.a,{A:"a"},"2",plan(),lambda r:b.write(self.a,"results",r),
                  lambda *_:self.fail("same-window transport"),lambda:T+timedelta(minutes=1),lambda _:None,
                  extra=["2026-12-25"])
        self.assertFalse(budget(self.a,T+timedelta(days=1,minutes=1))["quarantine"])
        self.execute(T+timedelta(days=1,minutes=1),run="3")
        self.assertFalse(any(t==calls[0] for _,t in self.calls))
    def test_legitimate_unattempted_tail_not_quarantine(self):
        g=q.make_grant([entitlement()],{A:"a"},T,"1",[target(1),target(2)],[],{},[])
        b.write(self.a,"grants",g)
        r=dict(schema=3,run="1",grant_sha=hashlib.sha256(q.canonical(g)).hexdigest(),accounts={A:[]},records=[])
        b.write(self.a,"results",r)
        self.assertFalse(budget(self.a)["quarantine"])
        self.assertEqual(budget(self.a)["remaining"],48)
    def test_content_addressed_grant_readback(self):
        from unittest.mock import Mock
        archive=object.__new__(m.Archive)
        archive.clean=Mock()
        folder=Mock();f=Mock()
        raw=m.packed({"test":1})
        f.name=hashlib.sha256(raw).hexdigest()+".json"
        f.stem=f.name[:-5]
        f.is_symlink.return_value=False
        f.read_bytes.return_value=raw
        folder.glob.return_value=[f]
        archive.safe=Mock(return_value=folder)
        self.assertEqual(list(archive.load("grants")),[{"test":1}])
        f.read_bytes.return_value=m.packed({"test":2})
        with self.assertRaises(m.Hold):list(archive.load("grants"))
    def test_receipt_scope_and_attempt_order(self):
        self.execute()
        r=self.a.data["results"][0]
        r["accounts"][A][0]["fingerprint"]="0"*64
        with self.assertRaises(q.Hold):budget(self.a)
        r["accounts"][A][0]["fingerprint"]=entitlement()["fingerprint"]
        r["records"][0]["target"]=target(1)
        with self.assertRaises(q.Hold):budget(self.a)
