import hashlib, unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
import hbt_recodex_pilot as m
import hbt_recodex_collect as b
import blinq_quota as q

T=datetime(2027,1,2,20,tzinfo=timezone.utc)
START=datetime(2025,10,4,19,tzinfo=timezone.utc)
A=m.ALIASES[0]
EXTRA=[b.TRIAL_DAY]
def gap(country="de-hbl"):
    return ((START,"alpha","beta"), [{"held":False,"league":country,"score":"34-24","first":"","second":""}])
def event(points=False):
    e={"id":123,"startTimestamp":int(START.timestamp()),
       "tournament":{"uniqueTournament":{"id":10},"category":{"id":20,"sport":{"slug":"handball"}}},
       "homeTeam":{"id":21,"name":"Alpha"},"awayTeam":{"id":22,"name":"Beta"},
       "status":{"type":"finished","code":100},"homeScore":{"current":34},"awayScore":{"current":24}}
    if points:
        e["homeScore"].update(period1=19,period2=15);e["awayScore"].update(period1=12,period2=12)
    return e
def headers(left=49):
    return {"x-ratelimit-requests-limit":"50","x-ratelimit-requests-remaining":str(left),"x-ratelimit-requests-reset":"3600"}

class Archive:
    def __init__(self):self.data={};self.sha="a"*40
    def load(self,k):return self.data.get(k,[])
    def append(self,path,data):self.data.setdefault(path.parent.name,[]).append(m.parse(data))
    def remote_sha(self,k):return self.sha
    def hdb_index(self,k):
        assert k==self.sha
        return dict([gap()])

class Tests(unittest.TestCase):
    def setUp(self):self.a=Archive();self.calls=[]
    def execute(self,at=T,keys=None,blank=None,fail=None):
        def get(key,target,now):
            self.assertEqual(len(self.a.load("grants")),len(self.a.load("results"))+1)
            self.calls.append(target)
            kind=target["kind"]
            if fail:raise fail
            raw=b"" if kind==blank else m.packed({"categories":[{"id":20,"name":"Germany"}]} if kind=="categories" else
                              {"events":[event()]} if kind=="category" else {"event":event(True)})
            return raw,headers(50-len(self.calls))
        return b.run(self.a,keys or {A:"a"},str(at),lambda r:b.write(self.a,"results",r),get,lambda:at,lambda _:None,extra=EXTRA)
    def test_exact_routes_and_three_attempts(self):
        result=self.execute()
        self.assertEqual([m.route(t,T) for t in self.calls],["/tournament/categories","/category/20/events/4/10/2025","/match/123"])
        self.assertEqual(result["records"][0]["candidate_missing_half_fields"],2)
        self.assertEqual(result["canonical_ready"],0)
        self.execute(T+timedelta(days=1));self.assertEqual(len(self.calls),3)
    def test_204_discovery_no_repeat(self):
        res=self.execute(blank="categories")
        self.assertEqual(res["records"][0]["status"],"no-usable")
        self.execute(T+timedelta(days=1));self.assertEqual(len(self.calls),1)
    def test_204_category_no_repeat(self):
        res=self.execute(blank="category")
        self.assertEqual(res["records"][0]["status"],"no-usable")
        self.execute(T+timedelta(days=1));self.assertEqual(len(self.calls),2)
    def test_timeout_interrupted(self):
        with self.assertRaises(m.Hold):self.execute(fail=TimeoutError())
        h,records=b.ledger(self.a)
        self.assertEqual(records[0]["status"],"lost")
        self.assertEqual(q.capacity(h[A],T.timestamp()+1,0),0)
        self.execute(T+timedelta(days=2));self.assertEqual(len(self.calls),1)
    def test_429_alias_only(self):
        result=self.execute(fail=m.HTTPError("url",429,"",headers(0),None))
        self.assertEqual(result["accounts"][A]["receipts"][0]["status"],"denied")
        self.assertEqual(len(self.calls),1)
        h,_=b.ledger(self.a);self.assertEqual(q.capacity(h[A],T.timestamp()+1,0),0)
    def test_interrupted_baseexception(self):
        with self.assertRaises(KeyboardInterrupt):self.execute(fail=KeyboardInterrupt())
        h,r=b.ledger(self.a)
        self.assertEqual(r[0]["status"],"lost")
        self.assertEqual(q.capacity(h[A],T.timestamp()+1,0),0)
        self.execute(T+timedelta(days=2));self.assertEqual(len(self.calls),1)
    def test_no_other_alias(self):
        with self.assertRaises(m.Hold):self.execute(keys={A:"a",m.ALIASES[1]:"b"})
        self.assertEqual(self.calls,[])
    def test_gate(self):
        env=dict(GITHUB_REPOSITORY=m.CODE_REPO,GITHUB_REF="refs/heads/main",GITHUB_EVENT_NAME="workflow_dispatch",GITHUB_RUN_ATTEMPT="1",
                 HBT_RECODEX_COLLECTION_ENABLED="on",HB_HISTORY_DAYS=b.TRIAL_DAY,HB_COLLECTION_APPROVAL=b.TRIAL_APPROVAL,HB_FREE_HEADROOM_BYTES="1000000000",HB_MAX_BILLABLE_BYTES="16000001")
        b.gate(env)
        for k in ("GITHUB_EVENT_NAME","HB_HISTORY_DAYS","HB_COLLECTION_APPROVAL","HB_FREE_HEADROOM_BYTES","HB_MAX_BILLABLE_BYTES"):
            with self.assertRaises(m.Hold):b.gate(dict(env,**{k:"off"}))
    def test_legacy_empty_and_grant_reconciliation(self):
        t=T.timestamp()
        target={"kind":"day","day":"2026-12-31"}
        self.a.data["grants"]=[dict(run="old",hdb_sha=self.a.sha,accounts={A:dict(count=1,at=t,end=t+1,targets=[target])})]
        self.a.data["results"]=[dict(run="old",hdb_sha=self.a.sha,accounts={A:dict(count=1,at=t,end=t+1,bytes=0,left=49,reset=t+3600)},
                   records=[dict(alias=A,target=target,status="no-usable")])]
        history,recs=b.ledger(self.a)
        self.assertEqual(history[A][0]["left"],49);self.assertEqual(recs[0]["status"],"no-usable")
        self.assertEqual(q.capacity(history[A],t+2,0),49)
        self.assertEqual(q.capacity(history[A],t+3601,0),50)
        self.assertNotEqual(b.queue(dict([gap()]),recs,T,EXTRA)[0],[target])
    def test_missing_receipt_debits_full_grant(self):
        t=T.timestamp();target={"kind":"categories"}
        grant=dict(run="x",hdb_sha=self.a.sha,accounts={A:dict(count=1,at=t,end=t+7200,targets=[target])})
        self.a.data["grants"]=[grant]
        self.a.data["results"]=[dict(schema=2,run="x",hdb_sha=self.a.sha,grant_sha=hashlib.sha256(m.packed(grant)).hexdigest(),
            accounts={A:dict(count=1,at=t,end=t+1,bytes=0,receipts=[])},records=[dict(alias=A,target=target,status="hold")])]
        h,r=b.ledger(self.a);self.assertEqual(r[0]["status"],"lost");self.assertEqual(q.capacity(h[A],t+60,0),0)
    def test_reset_completed_only_and_month(self):
        t=T.timestamp()
        initial=dict(at=t,count=50,end=t+3,reset=t+100,left=0,bytes=0,complete=True,verified_window=True)
        for day in range(4):
            when=t+day*200
            row=dict(initial,at=when,end=when+3,reset=when+100)
            self.assertEqual(q.capacity([row],when+10,0),0)
            self.assertEqual(q.capacity([row],when+101,0),50)
        self.assertEqual(q.capacity([dict(initial,verified_window=False)],t+101,0),0)
        self.assertEqual(q.capacity([dict(at=1,count=1,bytes=q.MONTH_BYTES)],90000,0),0)
    def test_bootstrap_only_on_confirmed_absence(self):
        archive=object.__new__(m.Archive)
        archive.git=Mock(return_value=b"present")
        archive.bootstrap_if_absent();self.assertEqual(archive.git.call_count,1)
        archive.git=Mock(side_effect=RuntimeError())
        with self.assertRaises(RuntimeError):archive.bootstrap_if_absent()
        archive.git=Mock(return_value=b"")
        archive.bootstrap_if_absent();self.assertEqual(archive.git.call_args.args,("push","-q","origin","HEAD:refs/heads/"+m.STATE_BRANCH))
    def test_transport_ref_readback(self):
        archive=object.__new__(m.Archive)
        archive.git=Mock(return_value=("a"*40+"\trefs/heads/"+m.STATE_BRANCH+"\n").encode())
        self.assertEqual(archive.remote_sha(),"a"*40)
        self.assertEqual(archive.git.call_args.args[:2],("ls-remote","--heads"))
        archive.git=Mock(return_value=("a"*40+"\trefs/heads/not-ours\n").encode())
        with self.assertRaises(m.Hold):archive.remote_sha()
    def test_category_binding_never_changes_on_restart(self):
        records=[dict(target={"kind":"categories"},status="ok",normalized=[{"category_id":20,"name":"Germany"},{"category_id":21,"name":"France"}]),
                 dict(target={"kind":"category","category":20,"day":b.TRIAL_DAY},status="no-usable")]
        self.assertEqual(b.queue(dict([gap("fr-proligue")]),records,T,EXTRA)[0],[])
    def test_comparison_country_is_proven(self):
        records=[dict(target={"kind":"categories"},status="ok",normalized=[{"category_id":20,"name":"Germany"}])]
        self.assertEqual(b.category_index(dict([gap("fr-proligue")]),records,20),{})
        self.assertEqual(b.category_index(dict([gap()]),records,20),dict([gap()]))
        with self.assertRaises(m.Hold):b.category_index(dict([gap()]),records,21)
    def test_country_and_category_identity(self):
        self.assertEqual(b.queue(dict([gap("unknown")]),[],T,EXTRA)[0],[])
        with self.assertRaises(m.Hold):m.normalize({"categories":[{"id":20,"name":"Germany"},{"id":21,"name":"Germany"}]},{"kind":"categories"})
        values,_=m.normalize({"events":[event()]},{"kind":"category","category":21,"day":b.TRIAL_DAY})
        self.assertEqual(values,[])
