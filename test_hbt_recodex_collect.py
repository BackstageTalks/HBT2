import copy, hashlib, unittest
from datetime import datetime, timedelta, timezone
import hbt_recodex_pilot as m
import hbt_recodex_collect as b
T=datetime(2027,1,1,10,tzinfo=timezone.utc)
def account(alias="RAPIDAPI_KEY",code="account01",remaining=50,max_calls=2):
    return {"alias":alias,"account":code,"remaining":remaining,"reset":(T+timedelta(hours=12)).isoformat(),
            "bandwidth_free_bytes":2_000_000_000,"bandwidth_window_reset":(T+timedelta(days=20)).isoformat(),"verified_at":T.isoformat(),"max_calls":max_calls}
def config(mode="history",accounts=None):
    return {"schema":2,"mode":mode,"verified_at":T.isoformat(),"free_hard_cap":50,"no_paid":True,
            "no_shared_consumer":True,"independent_accounts":True,
            "hdb_sha":"b"*40,"accounts":accounts or [account()],"max_total":2,"allow_lineups":False,
            "extra_history_days":[]}
def env(raw,mode):
    return {"GITHUB_REPOSITORY":m.CODE_REPO,"GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"workflow_dispatch",
            "GITHUB_RUN_ATTEMPT":"1","GITHUB_RUN_ID":"123","SPORT_SPLIT_ENABLED":"on","HBT_RECODEX_COLLECTION_ENABLED":"on",
            "HBT_RECODEX_DAILY_ENABLED":"on","GITHUB_SHA":"a"*40,"HBT_RECODEX_COLLECTION_APPROVAL":b.APPROVAL,
            "HBT_RECODEX_COLLECTION_APPROVED_SHA":"a"*40,"HBT_RECODEX_COLLECTION_MODE":mode,
            "HBT_RECODEX_COLLECTION_PLAN_SHA":hashlib.sha256(raw).hexdigest()}
def checked(p):
    raw=m.packed(p)
    return b.config(env(raw,p["mode"]),raw,T)
def claim(row,days_ago=2,target=None):
    when=T-timedelta(days=days_ago)
    return {"schema":1,"alias":row["alias"],"account":row["account"],"reset":(when+timedelta(hours=12)).isoformat(),
            "claimed_at":when.isoformat(),"target":target or {"kind":"day","day":"2026-12-19"},"remaining_before":50,"max_calls":1}
def proof(row,id="1",target=None):
    c=claim(row,target=target)
    return {id:c},{id:{"source":"recodex-handball","status":"ok","attempted":True,
       "target":c["target"],"normalized":[{"event_id":111}],"remaining_after":49}}
def gap(day=29,home="alpha",away="beta"):
    return ((datetime(2026,12,day,19,tzinfo=timezone.utc),home,away),
       [{"held":False,"score":"34-24","first":"","second":""}])
def v(day=29,event=111):
    return {"event_id":event,"competition_id":10,"category_id":20,"home_id":21,"away_id":22,
            "home":"Alpha","away":"Beta","start_utc":datetime(2026,12,day,19,tzinfo=timezone.utc).isoformat(),
            "final":[34,24],"first":None,"second":None,"canonical_id":None}
class Tests(unittest.TestCase):
    def test_gate_off(self):
        p=config();raw=m.packed(p);e=env(raw,p["mode"])
        for k in ("HBT_RECODEX_COLLECTION_ENABLED","GITHUB_REF","GITHUB_RUN_ATTEMPT","HBT_RECODEX_COLLECTION_APPROVED_SHA","HBT_RECODEX_COLLECTION_PLAN_SHA"):
            with self.assertRaises(m.Hold):b.config(dict(e,**{k:"off"}),raw,T)
    def test_modes_and_schedule(self):
        p=config();raw=m.packed(p);e=dict(env(raw,p["mode"]),GITHUB_EVENT_NAME="schedule")
        with self.assertRaises(m.Hold):b.config(e,raw,T)
        p=config("daily");raw=m.packed(p);e=dict(env(raw,p["mode"]),GITHUB_EVENT_NAME="schedule")
        self.assertEqual(b.config(e,raw,T)["mode"],"daily")
        with self.assertRaises(m.Hold):b.config(dict(e,HBT_RECODEX_DAILY_ENABLED="off"),raw,T)
    def test_hard_cap_and_bandwidth(self):
        p=config()
        for k,val in (("remaining",51),("max_calls",51),("bandwidth_free_bytes",1_000_000_000)):
            q=copy.deepcopy(p);q["accounts"][0][k]=val
            with self.assertRaises(m.Hold):checked(q)
        q=copy.deepcopy(p);q["no_paid"]=False
        with self.assertRaises(m.Hold):checked(q)
    def test_duplicate_account(self):
        with self.assertRaises(m.Hold):
            checked(config(accounts=[account(),account("RAPIDAPI_KEY_B","account01")]))
    def test_limit_across_pilot(self):
        r=account();c=claim(r,0);c["reset"]=r["reset"]
        entries={str(i):dict(c) for i in range(49)}
        self.assertEqual(b.bounds(r,entries,T),1)
        entries["50"]=c;self.assertEqual(b.bounds(r,entries,T),0)
    def test_rolling_window(self):
        r=account();c=claim(r,0)
        c["claimed_at"]=(T-timedelta(hours=13)).isoformat();c["reset"]=(T-timedelta(hours=1)).isoformat()
        self.assertEqual(b.bounds(r,{str(i):c for i in range(49)},T),1)
    def test_alias_binding(self):
        r=account();c=claim(r);c["account"]="another01"
        with self.assertRaises(m.Hold):b.bounds(r,{"1":c},T)
    def test_pilot_required(self):
        r=account();p=checked(config());q=[{"kind":"day","day":"2026-12-29"}]
        with self.assertRaises(m.Hold):b.cap_assignment(p,q,{}, {},T)
        cs,rs=proof(r)
        self.assertTrue(b.pilot_proven(r,cs,rs))
        self.assertEqual(len(b.cap_assignment(p,q,cs,rs,T)[0][1]),1)
        rs["1"]["remaining_after"]=48
        with self.assertRaises(m.Hold):b.cap_assignment(p,q,cs,rs,T)
    def test_stale_snapshot(self):
        r=account();p=checked(config());q=[{"kind":"day","day":"2026-12-29"}];cs,rs=proof(r)
        cs["2"]=claim(r,0)
        with self.assertRaises(m.Hold):b.cap_assignment(p,q,cs,rs,T)
    def test_history_queue(self):
        p=checked(config());idx=dict([gap(29),gap(30)])
        cs,rs=proof(account(),target={"kind":"day","day":"2026-12-29"})
        self.assertEqual(b.make_queue(p,idx,cs,rs,T),[{"kind":"day","day":"2026-12-30"}])
        p=checked(dict(config(),extra_history_days=["2020-05-01"]))
        self.assertIn({"kind":"day","day":"2020-05-01"},b.make_queue(p,idx,cs,rs,T))
    def test_daily_queue(self):
        p=checked(config("daily"))
        self.assertEqual(b.make_queue(p,{}, {},{},T),[{"kind":"day","day":"2026-12-31"}])
        self.assertFalse(any(t.get("day")=="2026-12-28" for t in b.make_queue(p,dict([gap(28)]),{}, {},T)))
    def test_details_native_exact(self):
        p=checked(config("details"));record={"status":"ok","normalized":[v()]}
        self.assertFalse(b.make_queue(p,{}, {},{"1":record},T))
        self.assertEqual(b.make_queue(p,dict([gap()]),{},{"1":record},T),[{"kind":"detail","event_id":111},{"kind":"statistics","event_id":111}])
        bad=dict(v(),home="other")
        self.assertFalse(b.make_queue(p,dict([gap()]),{},{"1":record,"2":{"status":"ok","normalized":[bad]}},T))
    def test_lineups_only_approved(self):
        p=checked(dict(config("details"),allow_lineups=True))
        self.assertIn({"kind":"lineups","event_id":111},b.make_queue(p,dict([gap()]),{},{"1":{"status":"ok","normalized":[v()]}},T))
    def test_monthly_reservation(self):
        p=checked(config());r=account();c=claim(r,0)
        with self.assertRaises(m.Hold):b.bandwidth_budget(r,{"1":c},T,r["bandwidth_window_reset"],T,p["run_id"],p["plan_hash"])
        c.update(collector="bulk-v1",bandwidth_window_reset=r["bandwidth_window_reset"],run_id=p["run_id"],plan_hash=p["plan_hash"])
        self.assertEqual(b.bandwidth_budget(r,{"1":c},T,r["bandwidth_window_reset"],T,p["run_id"],p["plan_hash"]),(r["bandwidth_free_bytes"]-b.BANDWIDTH_MIN-b.BANDWIDTH_RESERVE)//b.BANDWIDTH_RESERVE)
    def test_run_stops_no_fallback(self):
        r1,r2=account(),account("RAPIDAPI_KEY_B","account02");p=checked(config(accounts=[r1,r2]))
        c1,s1=proof(r1);c2,s2=proof(r2,"2",{"kind":"day","day":"2026-12-20"})
        class A:
            actions=[]
            def records(self):return {**c1,**c2},{**s1,**s2}
            def hdb_index(self,*a):return dict([gap(29),gap(30)])
            def reserve_bulk(self,*a):self.actions.append("claim");return "x"
            def save(self,k,p):self.actions.append(p["status"])
        a=A();calls=[]
        def get(*x):calls.append(x[0]);raise m.Hold("http-429")
        with self.assertRaises(m.Hold):b.run(p,{r1["alias"]:"a",r2["alias"]:"b"},a,get,lambda:T,lambda _:None)
        self.assertEqual(calls,["a"]);self.assertEqual(a.actions,["claim","hold"])
    def test_run_all_success(self):
        r=account();p=checked(config())
        cs,rs=proof(r)
        class A:
            def records(self):return cs,rs
            def hdb_index(self,*a):return dict([gap(29),gap(30)])
            def reserve_bulk(self,*a):return "x"
            def save(self,k,p):pass
        seen=[]
        def get(key,target,row,clock):
            seen.append(row["remaining"]);return None,b"",row["remaining"]-1
        counts=b.run(p,{r["alias"]:"a"},A(),get,lambda:T,lambda _:None)
        self.assertEqual(seen,[50,49]);self.assertEqual(counts["attempts"],2);self.assertEqual(counts["canonical_ready"],0)

    def test_actual_reservation_chain(self):
        r=account();p=checked(config());cs,rs=proof(r)
        a=object.__new__(b.BulkArchive)
        a.records=lambda:(cs,rs)
        def append(path,data):
            self.assertIn("claims",path.parts);key=path.stem
            self.assertEqual(hashlib.sha256(data).hexdigest(),key);cs[key]=m.parse(data)
        a.append=append
        t1={"kind":"day","day":"2026-12-29"};t2={"kind":"day","day":"2026-12-30"}
        key=a.reserve_bulk(r,t1,T,p,0)
        self.assertEqual(cs[key]["max_calls"],1)
        with self.assertRaises(m.Hold):a.reserve_bulk(dict(r,remaining=49),t2,T+timedelta(seconds=5),p,1)
        rs[key]={"status":"ok","attempted":True,"remaining_after":49,"captured_at":T.isoformat()}
        with self.assertRaises(m.Hold):a.reserve_bulk(dict(r,remaining=48),t2,T+timedelta(seconds=5),p,1)
        key2=a.reserve_bulk(dict(r,remaining=49),t2,T+timedelta(seconds=5),p,1)
        self.assertIn(key2,cs)
        self.assertEqual(cs[key2]["remaining_before"],49)
    def test_multiple_account_partition(self):
        r1,r2=account(),account("RAPIDAPI_KEY_B","account02")
        p=checked(dict(config(accounts=[r1,r2]),max_total=4))
        c1,s1=proof(r1);c2,s2=proof(r2,"2",{"kind":"day","day":"2026-12-20"})
        targets=[{"kind":"day","day":f"2026-12-{i}"} for i in (27,28,29,30)]
        parts=b.cap_assignment(p,targets,{**c1,**c2},{**s1,**s2},T)
        self.assertEqual([(r["alias"],len(ts)) for r,ts in parts],[("RAPIDAPI_KEY",2),("RAPIDAPI_KEY_B",2)])

    def test_slow_reservation_blocks_transport(self):
        for delay, expected in ((timedelta(minutes=4),0),(timedelta(minutes=9),1)):
            with self.subTest(delay=delay):
                r=account()
                if not expected:
                    r["bandwidth_window_reset"]=(T+timedelta(minutes=6)).isoformat()
                p=checked(config(accounts=[r]))
                calls=[];saved=[]
                class Archive:
                    now=T
                    def records(self):return proof(r)
                    def hdb_index(self,*args):return dict([gap(29),gap(30)])
                    def reserve_bulk(self,*args):
                        if len(calls)==expected:self.now+=delay
                        return "x"
                    def save(self,key,packet):saved.append(packet)
                a=Archive()
                def get(key,target,row,clock):
                    calls.append(target)
                    return None,b"",row["remaining"]-1
                with self.assertRaisesRegex(m.Hold,"proof-or-window-stale"):
                    b.run(p,{r["alias"]:"a"},a,get,lambda:a.now,lambda _:None)
                self.assertEqual(len(calls),expected)
                self.assertEqual(saved[-1]["status"],"hold")
                self.assertFalse(saved[-1]["attempted"])
