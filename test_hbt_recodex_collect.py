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

class Tests(unittest.TestCase):
    def setUp(self):
        self.a=Archive()
    def execute(self,at=T,keys=None,fail=None):
        left=iter(range(49,-1,-1))
        def get(key,t,now):
            if key=="a" and fail:raise fail
            return b"{}",{"x-ratelimit-requests-"+k:str(n) for k,n in zip(("limit","remaining","reset"),(50,next(left),3600))}
        with patch.object(m,"normalize",return_value=([v(event=111+at.day)],{})):
            return b.run(self.a,keys or {A:"a"},str(at),lambda r:b.write(self.a,"results",r),get,lambda:at,lambda _:None,extra=["2026-12-25"])
    def test_timeout_then_next_day(self):
        with self.assertRaises(m.Hold):self.execute(fail=TimeoutError())
        result=self.execute(T+timedelta(days=1,seconds=1))
        self.assertEqual(result["records"][0]["status"],"ok")
    def test_429(self):
        res=self.execute(keys={A:"a",B:"b"},fail=m.HTTPError("url",429,"",{},None))
        self.assertEqual(res["records"][1]["status"],"ok")
        h,_=b.ledger(self.a)
        self.assertEqual(q.capacity(h[A],T.timestamp()+1,0),0)
        self.assertEqual(q.capacity(h[A],T.timestamp()+86401,0),50)
    def test_sha_and_gate(self):
        env=dict(GITHUB_REPOSITORY=m.CODE_REPO,GITHUB_REF="refs/heads/main",GITHUB_EVENT_NAME="schedule",GITHUB_RUN_ATTEMPT="1")
        with self.assertRaises(m.Hold):b.gate(env)
        for i in range(2):
            self.a.sha=str(i)*40
            b.gate(dict(env,GITHUB_SHA=self.a.sha,HBT_RECODEX_COLLECTION_ENABLED="on"))
            self.assertEqual(self.execute(T+timedelta(days=i))["hdb_sha"],self.a.sha)
    def test_crash(self):
        t=T.timestamp()
        b.write(self.a,"grants",dict(run="1",accounts={A:dict(count=50,at=t,end=t+7200,targets=[])}))
        self.assertEqual(q.capacity(b.ledger(self.a)[0][A],t+300,t),0)
    def test_month(self):
        h=[dict(at=1,count=1,bytes=q.MONTH_BYTES)]
        self.assertEqual(q.capacity(h,90000,0),0)
        self.assertEqual(q.capacity(h,90000,89999),50)
    def test_retry_limit_and_stats(self):
        r=dict(target=dict(kind="day",day="2026-12-31"),status="hold")
        self.assertFalse(b.queue({},[r]*3,T)[0])
        self.assertEqual(len(b.queue({},[r]*2,T)[0]),1)
        ok=dict(r,status="ok",normalized=[v()])
        self.assertEqual(b.queue(dict([gap()]),[ok],T)[0],[dict(kind="statistics",event_id=111)])
        self.assertFalse(b.queue({},[ok],T)[0])
    def test_header(self):
        with self.assertRaises(ValueError):q.window({},1)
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
    def test_denial_uses_provider_reset(self):
        headers={"x-ratelimit-requests-limit":"50","x-ratelimit-requests-remaining":"0",
                 "x-ratelimit-requests-reset":"1800"}
        res=self.execute(keys={A:"a",B:"b"},fail=m.HTTPError("url",429,"",headers,None))
        self.assertEqual(res["accounts"][A]["blocked"],T.timestamp()+1800)
        self.assertEqual(res["accounts"][B]["count"],1)
        history,_=b.ledger(self.a)
        self.assertEqual(q.capacity(history[A],T.timestamp()+1801,0),49)

    def test_single_target_rotates_away_from_denied_key(self):
        with self.assertRaises(m.Hold):
            self.execute(fail=m.HTTPError("url",403,"",{},None))
        result=self.execute(T+timedelta(days=1,seconds=1),keys={A:"a",B:"b"})
        self.assertEqual(result["records"][0]["alias"],B)
