import copy, hashlib, unittest
from datetime import datetime, timezone, timedelta
from email.message import Message
import hbt_recodex_pilot as m

T=datetime(2027,1,1,10,tzinfo=timezone.utc)
def row(alias="RAPIDAPI_KEY", day="2026-12-19",account="account01"):
    return {"alias":alias,"account":account,"remaining":50,"reset":(T+timedelta(hours=12)).isoformat(),
            "bandwidth_free_bytes":2_000_000_000,"target":{"kind":"category","category":20,"day":day}}
def p(rows=None):
    return {"verified_at":T.isoformat(),"free_hard_cap":50,"no_paid":True,"no_shared_consumer":True,
            "independent_accounts":True,"phase":"discovery","hdb_sha":"b"*40,"approved_rows":rows or [row()]}
def env(payload):
    return {"GITHUB_REPOSITORY":m.CODE_REPO,"GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"workflow_dispatch",
            "GITHUB_RUN_ATTEMPT":"1","SPORT_SPLIT_ENABLED":"on","HBT_RECODEX_PILOT_ENABLED":"on",
            "GITHUB_SHA":"a"*40,"HBT_RECODEX_APPROVAL":m.APPROVAL,"HBT_RECODEX_APPROVED_SHA":"a"*40,
            "HBT_RECODEX_PLAN_SHA":hashlib.sha256(payload).hexdigest()}
def valid_plan(data):
    raw=m.packed(data)
    return m.plan(env(raw),T,raw)
def event():
    return {"id":123,"startTimestamp":int(datetime(2026,12,19,19,tzinfo=timezone.utc).timestamp()),
       "tournament":{"uniqueTournament":{"id":10},"category":{"id":20,"sport":{"slug":"handball"}}},
       "homeTeam":{"id":21,"name":"Alpha"},"awayTeam":{"id":22,"name":"Beta"},
       "status":{"type":"finished","code":100},"homeScore":{"current":34,"period1":19,"period2":15},"awayScore":{"current":24,"period1":12,"period2":12}}
def headers(limit="50",remaining="49",reset="43200"):
    h=Message()
    h["x-ratelimit-requests-limit"]=limit; h["x-ratelimit-requests-remaining"]=remaining; h["x-ratelimit-requests-reset"]=reset
    return h
class TestPilot(unittest.TestCase):
    def test_gate_off(self):
        raw=m.packed(p()); e=env(raw)
        for k in ("GITHUB_RUN_ATTEMPT","GITHUB_REF","GITHUB_EVENT_NAME","HBT_RECODEX_PILOT_ENABLED","HBT_RECODEX_APPROVED_SHA","HBT_RECODEX_PLAN_SHA"):
            bad=dict(e,**{k:"off"})
            with self.assertRaises(m.Hold): m.plan(bad,T,raw)
    def test_valid_plan(self): self.assertEqual(valid_plan(p()),p())
    def test_duplicate_account(self):
        with self.assertRaises(m.Hold): valid_plan(p([row(),row("RAPIDAPI_KEY_B","2026-12-20")]))
    def test_duplicate_alias(self):
        with self.assertRaises(m.Hold): valid_plan(p([row(),row("RAPIDAPI_KEY","2026-12-20","account02")]))
    def test_duplicate_route(self):
        with self.assertRaises(m.Hold): valid_plan(p([row(),row("RAPIDAPI_KEY_B","2026-12-19","account02")]))
    def test_proof_and_bandwidth(self):
        for k in ("no_paid","no_shared_consumer","independent_accounts"):
            b=p();b[k]=False
            with self.assertRaises(m.Hold): valid_plan(b)
        for k,v in (("remaining",0),("remaining",51),("bandwidth_free_bytes",5),("reset",T.isoformat())):
            b=p();b["approved_rows"][0][k]=v
            with self.assertRaises(m.Hold): valid_plan(b)
    def test_routes(self):
        self.assertEqual(m.route(row()["target"],T),"/category/20/events/19/12/2026")
        self.assertEqual(m.route({"kind":"statistics","event_id":123},T),"/match/123/statistics")
        for t in ({"kind":"day","day":"2026-12-19"},{"kind":"category","category":20,"day":"2027-01-01"},{"kind":"detail","event_id":"123"},{"kind":"day","day":"2026-01-01","host":"other"}):
            with self.assertRaises(m.Hold):m.route(t,T)
    def test_phase(self):
        b=p(); b["approved_rows"][0]["target"]={"kind":"statistics","event_id":123}
        with self.assertRaises(m.Hold):valid_plan(b)
        b["phase"]="native-detail"; self.assertEqual(valid_plan(b),b)
    def test_quota(self):
        self.assertEqual(m.quota(headers(),row(),T),49)
        for h in (headers(limit="500"),headers(remaining="48"),headers(reset="60"),Message()):
            with self.assertRaises(m.Hold): m.quota(h,row(),T)
        h=headers();h["x-ratelimit-requests-limit"]="50"
        with self.assertRaises(m.Hold):m.quota(h,row(),T)
    def test_finished_halves(self):
        values,held=m.normalize({"events":[event()]},row()["target"])
        self.assertEqual(len(values),1);self.assertEqual(values[0]["first"],[19,12]);self.assertEqual(values[0]["second"],[15,12])
        self.assertIsNone(values[0]["canonical_id"])
    def test_no_invented_half(self):
        e=event();del e["homeScore"]["period1"]
        vals,_=m.normalize({"events":[e]},row()["target"])
        self.assertIsNone(vals[0]["first"])
    def test_reject_conflicts(self):
        for field,val in (("period2",14),("period3",2),("normaltime",33)):
            e=event();e["homeScore"][field]=val
            self.assertFalse(m.normalize({"events":[e]},row()["target"])[0])
        e=event();e["status"]["code"]=120
        self.assertFalse(m.normalize({"events":[e]},row()["target"])[0])
    def test_duplicate_id(self):
        self.assertFalse(m.normalize({"events":[event(),event()]},row()["target"])[0])
    def test_scope_and_partial(self):
        self.assertFalse(m.normalize({"events":[event()]},dict(row()["target"],day="2026-12-20"))[0])
        with self.assertRaises(m.Hold):m.normalize({"events":[event()],"hasMore":True},row()["target"])
    def test_stats_only_native(self):
        target={"kind":"statistics","event_id":123}
        body={"eventId":123,"statistics":[{"period":"ALL","groups":[{"statisticsItems":[{"name":"Shots","homeValue":45,"awayValue":40},{"name":"Goalkeeper saves","homeValue":10,"awayValue":9}]}]}]}
        prior=m.signature(event(),row()["target"])
        with self.assertRaises(m.Hold):m.normalize(body,target)
        values,_=m.normalize(body,target,prior)
        self.assertEqual(values[0]["statistics"],{"shots":[45,40],"saves":[10,9]})
        with self.assertRaises(m.Hold):m.normalize(dict(body,eventId=456),target,prior)
        body["statistics"][0]["groups"][0]["statisticsItems"][0]["homeValue"]=12
        with self.assertRaises(m.Hold):m.normalize(body,target,prior)
    def test_lineups(self):
        good={"home":{"players":[{"player":{"id":1}}]},"away":{"players":[{"player":{"id":2}}]}}
        self.assertEqual(m.lineups(good),{"home_player_ids":[1],"away_player_ids":[2]})
        bad=copy.deepcopy(good);bad["away"]=bad["home"]
        with self.assertRaises(m.Hold):m.lineups(bad)
    def test_comparison(self):
        v=m.signature(event(),row()["target"]);k=(m.dt(v["start_utc"]),"alpha","beta")
        d={"held":False,"score":"34-24","first":"","second":""}
        self.assertEqual(m.comparison([v],{k:[d]}),({"name_time_score_gap":1},2))
        self.assertEqual(m.comparison([v],{k:[d,d]}),({"ambiguous":1},0))
        self.assertEqual(m.comparison([v],{k:[dict(d,held=True)]}),({"overlay_or_duplicate_held":1},0))
        self.assertEqual(m.comparison([v],{k:[dict(d,first="15-12")]}),({"period_conflict":1},0))
    def test_claim_window(self):
        old={"alias":row()["alias"],"account":row()["account"],"reset":row()["reset"],"claimed_at":T.isoformat()}
        a=object.__new__(m.Archive)
        with self.assertRaises(m.Hold):a.check_claim(row(),T+timedelta(hours=13),[old])
        a.check_claim(row(),T+timedelta(days=1),[old])
        with self.assertRaises(m.Hold):a.check_claim(row(account="another01"),T+timedelta(days=1),[old])
    def test_run_stop_and_claim_order(self):
        class A:
            def __init__(self):self.actions=[]
            def preflight(self,*x):self.actions.append("preflight")
            def hdb_index(self,*x):return {}
            def existing_ids(self):return set()
            def reserve(self,*x):self.actions.append("reserve");return "claim"
            def save(self,k,packet):self.actions.append(packet["status"])
        a=A(); rows=[row(),row("RAPIDAPI_KEY_B","2026-12-20","account02")]; data=p(rows)
        calls=[]
        def get(*args):
            calls.append(1);self.assertEqual(a.actions[-1],"reserve");raise m.Hold("http-401")
        with self.assertRaises(m.Hold):m.run(data,{rows[0]["alias"]:"a",rows[1]["alias"]:"b"},a,get,lambda:T)
        self.assertEqual(calls,[1]);self.assertEqual(a.actions,["preflight","reserve","hold"])
        a=A()
        with self.assertRaises(m.Hold):m.run(data,{rows[0]["alias"]:"a"},a,get,lambda:T)
        self.assertEqual(a.actions,[])
        with self.assertRaises(m.Hold):m.run(data,{rows[0]["alias"]:"a",rows[1]["alias"]:"a"},a,get,lambda:T)
        self.assertEqual(a.actions,[])
    def test_run_success(self):
        class A:
            def preflight(self,*x):pass
            def hdb_index(self,*x):return {}
            def existing_ids(self):return set()
            def reserve(self,*x):return "claim"
            def save(self,k,packet):self.saved=packet
        a=A()
        result=m.run(p(),{"RAPIDAPI_KEY":"key"},a,lambda *x:({"events":[event()]},b"{}",49),lambda:T)
        self.assertEqual(result["attempts"],1);self.assertEqual(result["halves"],1)
        self.assertEqual(result["canonical_ready"],0);self.assertEqual(a.saved["status"],"ok")
