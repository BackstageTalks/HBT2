import copy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch
from pathlib import Path
import subprocess
import tempfile

import hbt_sap_gap_pilot as m

NOW=datetime(2026,12,31,9,tzinfo=timezone.utc)
RESET=(NOW+timedelta(days=1)).replace(hour=0,minute=0)
ENV={"GITHUB_REPOSITORY":"BackstageTalks/HBT2","GITHUB_REF":"refs/heads/main",
     "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","GITHUB_RUN_ID":"1",
     "GITHUB_SHA":"a"*40,"HBT_SAP_APPROVED_SHA":"a"*40,
     "SPORT_SPLIT_ENABLED":"on","HBT_SAP_PILOT_ENABLED":"on","HBT_SAP_APPROVAL":m.APPROVAL,
     "HBT_SAP_FREE_CONFIRMED":"true","SAP_HBTBT":"synthetic-key"}


def event(day, i, country="Netherlands", league="Eredivisie"):
    return {"id":i,"tournament":{"name":league,"category":{"name":country},
              "uniqueTournament":{"id":100+i,"name":league,"category":{"name":country}}},
            "startTimestamp":int(datetime.fromisoformat(day+"T15:00:00+00:00").timestamp()),
            "homeTeam":{"id":1000+i},"awayTeam":{"id":2000+i},
            "homeScore":{"current":31,"period1":15,"period2":16},
            "awayScore":{"current":30,"period1":16,"period2":14},
            "status":{"type":"finished","code":100}}


def statistics(values):
    return {"statistics":[{"period":"ALL","groups":[{"statisticsItems":[
        {"name":k,"homeValue":a,"awayValue":b} for k,(a,b) in values.items()]}]}]}


class Archive:
    def __init__(self):
        self.claims=[]
        self.receipts=[]
        self.verifications=0
        self.fail_verify_at=None
    def claim(self, day, run_id):
        if self.claims:
            raise m.Hold("already-claimed")
        self.claims.append((day,run_id))
        return b"proof"
    def verify_claim(self, day, proof):
        self.verifications+=1
        if proof!=b"proof" or not self.claims:
            raise m.Hold("claim-not-committed")
        if self.fail_verify_at is not None and self.verifications>=self.fail_verify_at:
            raise m.Hold("state-advanced")
    def save_receipt(self, day, proof, report):
        self.verify_claim(day,proof)
        if proof!=b"proof":
            raise ValueError()
        self.receipts.append(report)


class Fake:
    def __init__(self,archive):
        self.archive=archive
        self.calls=[]
        self.left=100
        self.status_plan="Free"
        self.bad_at=None
        self.header_at=None
        self.swap_detail=False
        self.events={
          m.DAYS[0]: [event(m.DAYS[0],1),event(m.DAYS[0],2,"Germany","Bundesliga")],
          m.DAYS[1]: [event(m.DAYS[1],3,"Spain","División de Honor Plata")],
          m.DAYS[2]: [event(m.DAYS[2],4,"Denmark","Herreligaen")],
        }
    def __call__(self,key,path):
        assert self.archive.claims, "metered call before durable claim"
        assert self.archive.verifications==len(self.calls)+1, "metered call without private ref and claim revalidation"
        assert key==ENV["SAP_HBTBT"]
        self.calls.append(path)
        self.left-=1
        if self.bad_at==len(self.calls):
            raise m.Hold("http-403")
        hdr={"x-ratelimit-limit":"100","x-ratelimit-remaining":str(self.left),"x-ratelimit-reset":RESET.isoformat()}
        if self.header_at==len(self.calls):
            hdr={}
        if path=="/status":
            return {"success":True,"account":{"plan":self.status_plan},
                    "usage":{"daily_limit":100,"remaining":self.left,"requests_today":100-self.left,
                             "reset_at":RESET.isoformat()}}, {}
        if "/schedule/" in path:
            d=path.split("/")[-1].split("?")[0]
            return {"events":copy.deepcopy(self.events[d])},hdr
        if path.endswith("/statistics"):
            return statistics({"Goals":(31,30),"Total shots":(45,50),"Saves":(20,14),"7m goals":(5,4),"7m penalties":(5,5)}),hdr
        if path.endswith("/lineups"):
            return {"home":{"players":[{"player":{"id":7}}]},"away":{"players":[{"player":{"id":8}}]}},hdr
        eid=int(path.split("/")[-1])
        e=copy.deepcopy(next(e for events in self.events.values() for e in events if e["id"]==eid))
        if self.swap_detail:
            e["homeTeam"],e["awayTeam"]=e["awayTeam"],e["homeTeam"]
        return {"event":e},hdr


class Pilot(unittest.TestCase):
    def setUp(self):
        self.archive=Archive()
        self.fake=Fake(self.archive)
    def run_pilot(self,env=ENV,revision=lambda:ENV["GITHUB_SHA"]):
        return m.run(lambda:self.archive,env,self.fake,lambda:NOW,revision=revision)
    def test_exact_cap_aggregate_only(self):
        r=self.run_pilot()
        self.assertEqual(r["outcome"],"COMPLETE_AGGREGATE_ONLY")
        self.assertEqual(len(self.fake.calls),14)
        self.assertEqual(r["counts"]["attempts"],14)
        self.assertEqual(r["counts"]["detail_verified"],4)
        self.assertEqual(r["stat_counts"]["saves"],4)
        self.assertEqual(r["stat_counts"]["seven_m_goals"],4)
        self.assertEqual(r["stat_counts"]["lineups_both_native"],2)
        self.assertEqual(len(self.archive.receipts),1)
        self.assertNotIn("synthetic-key",str(r))
        self.assertNotIn("startTimestamp",str(r))
    def test_default_off_wrong_key_and_retry(self):
        for env in ({**ENV,"HBT_SAP_PILOT_ENABLED":"off"},
                    {**ENV,"SAP_HBTBT":"","SAP":"alternate"},
                    {**ENV,"GITHUB_RUN_ATTEMPT":"2"}):
            self.assertEqual(self.run_pilot(env)["outcome"],"STOPPED")
        self.assertEqual(self.fake.calls,[])
        self.assertEqual(self.archive.claims,[])
    def test_wrong_unpinned_or_mismatched_sha_never_claims_or_contacts(self):
        for env in ({**ENV,"HBT_SAP_APPROVED_SHA":""},
                    {**ENV,"HBT_SAP_APPROVED_SHA":"a"*39},
                    {**ENV,"HBT_SAP_APPROVED_SHA":"b"*40},
                    {**ENV,"HBT_SAP_APPROVED_SHA":"A"*40,"GITHUB_SHA":"A"*40}):
            self.assertEqual(self.run_pilot(env)["reason"],"approved-sha-mismatch")
        self.assertEqual(self.run_pilot(revision=lambda:"c"*40)["reason"],"approved-sha-mismatch")
        self.assertEqual(self.fake.calls,[])
        self.assertEqual(self.archive.claims,[])

    def test_pre_contact_stale_branch_stops_before_status_or_next_data(self):
        for failed, expected in ((1,0),(2,1),(3,2)):
            with self.subTest(failed=failed):
                self.setUp()
                self.archive.fail_verify_at=failed
                result=self.run_pilot()
                self.assertEqual(result["reason"],"receipt-not-confirmed")
                self.assertEqual(result["prior_stop_reason"],"state-advanced")
                self.assertEqual(result["counts"]["attempts"],expected)
                self.assertEqual(len(self.fake.calls),expected)
                self.assertEqual(len(self.archive.claims),1)

    def test_stop_after_uncertain_quota_and_preserve_claim(self):
        self.fake.header_at=2
        self.assertEqual(self.run_pilot()["reason"],"quota-headers-unverified")
        self.assertEqual(len(self.fake.calls),2)
        self.assertEqual(self.run_pilot()["reason"],"already-claimed")
        self.assertEqual(len(self.fake.calls),2)
    def test_not_free_stops_at_status(self):
        self.fake.status_plan="Pro"
        self.assertEqual(self.run_pilot()["reason"],"not-free")
        self.assertEqual(self.fake.calls,["/status"])
    def test_403_stops_no_retry(self):
        self.fake.bad_at=3
        self.assertEqual(self.run_pilot()["reason"],"http-403")
        self.assertEqual(len(self.fake.calls),3)
    def test_identity_conflict_blocks_statistics(self):
        self.fake.swap_detail=True
        r=self.run_pilot()
        self.assertEqual(r["counts"]["identity_held"],4)
        self.assertEqual(len(self.fake.calls),8)
        self.assertFalse(any("statistics" in p for p in self.fake.calls))
    def test_duplicate_schedule_id_withheld(self):
        self.fake.events[m.DAYS[0]].append(self.fake.events[m.DAYS[0]][0])
        r=self.run_pilot()
        self.assertEqual(r["counts"]["duplicate_schedule_ids"],1)
        self.assertEqual(r["counts"]["detail_verified"],3)
    def test_current_or_extra_time_invalid(self):
        e=event(m.DAYS[0],1)
        self.assertIsNone(m.signature(e,m.DAYS[1]))
        e["homeScore"]["overtime"]=2
        self.assertIsNone(m.signature(e,m.DAYS[0]))
    def test_false_stats_and_lineups_rejected(self):
        self.assertEqual(m.stats(statistics({"Goals":(30,31),"Saves":(4,5)}),(31,30))[0],"conflicting-final")
        self.assertEqual(m.stats(statistics({"Name":(1,2)}),(31,30))[0],"unrecognized")
        self.assertEqual(m.stats(statistics({"Saves":(True,2)}),(31,30))[0],"unrecognized")
        self.assertEqual(m.stats(None,(31,30))[0],"missing")
        self.assertFalse(m.lineup({"home":{"players":[{"player":{"id":7}}]},"away":{"players":[{"player":{"id":7}}]}}))
    def test_embedded_identity_conflicts(self):
        ids=(1,2,3,4)
        self.assertFalse(m.response_matches({"eventId":2},ids))
        self.assertFalse(m.response_matches({"event":{"id":1,"awayTeam":{"id":3}}},ids))
        self.assertTrue(m.response_matches({},ids))
        e=event(m.DAYS[0],1)
        e["tournament"]["category"]["sport"]={"slug":"football"}
        self.assertIsNone(m.signature(e,m.DAYS[0]))
        e=event(m.DAYS[0],1)
        e["homeScore"]["period1"]=16
        self.assertIsNone(m.signature(e,m.DAYS[0]))

    def test_actual_checkout_guard_rejects_dirty_tree(self):
        with patch.object(m.subprocess,"check_output",side_effect=["a"*40+"\n","?? unrelated\n"]):
            with self.assertRaisesRegex(m.Hold,"checkout-dirty"):
                m.checkout_revision()
        with patch.object(m.subprocess,"check_output",side_effect=["a"*40+"\n",""]):
            self.assertEqual(m.checkout_revision(),"a"*40)

    def test_bad_quota_reset(self):
        with self.assertRaises(m.Hold):
            m.header_quota({"x-ratelimit-limit":"100","x-ratelimit-remaining":"90","x-ratelimit-reset":RESET.isoformat()},95,RESET,False)
        with self.assertRaises(m.Hold):
            m.header_quota({"x-ratelimit-limit":"100","x-ratelimit-remaining":"94","x-ratelimit-reset":NOW.isoformat()},95,RESET,False)


class LocalArchive(unittest.TestCase):
    def make(self,tmp):
        root=Path(tmp);remote=root/"remote.git";work=root/"state"
        def git(p,*args,authenticated=False):
            return subprocess.run(["git","-C",str(p),*args],check=True,capture_output=True).stdout
        git(root,"init","--bare","-q",str(remote));git(root,"init","-q","-b",m.BRANCH,str(work))
        git(work,"remote","add","origin",str(remote));git(work,"config","user.name","Synthetic");git(work,"config","user.email","synthetic@example.invalid")
        (work/"README.md").write_text("isolated\n");git(work,"add","README.md");git(work,"commit","-qm","fixture");git(work,"push","-q","origin",m.BRANCH);git(work,"push","-q","origin",f"HEAD:refs/heads/{m.LIVE_BRANCH}")
        a=m.Archive.__new__(m.Archive);a.path=work;a.remote=str(remote);a.live_sha=git(work,"rev-parse","HEAD").decode().strip()
        a.remote_sha=lambda:git(work,"ls-remote","--heads","origin","refs/heads/"+m.BRANCH).decode().split("\t")[0]
        return a,git,remote

    def test_exact_reserve_and_receipt_one_shot(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,_=self.make(d)
            with patch.object(m.sport_state,"git",git):
                proof=a.claim("2026-12-31","1")
                self.assertEqual(git(a.path,"show","HEAD:research/sap-handball/pilot-v1.json"),proof)
                self.assertEqual(git(a.path,"show","HEAD:research/sap-handball/claims/2026-12-31.json"),proof)
                a.save_receipt("2026-12-31",proof,{"attempts":14})
                self.assertEqual(git(a.path,"show","HEAD:README.md"),b"isolated\n")
                with self.assertRaisesRegex(m.Hold,"already-claimed"):
                    a.claim("2027-01-01","2")
                with self.assertRaisesRegex(m.Hold,"already-claimed"):
                    a.save_receipt("2026-12-31",proof,{"attempts":15})
                with self.assertRaisesRegex(m.Hold,"already-claimed"):
                    a.append({Path("ledger.json"):b"other"})

    def test_dirty_or_remote_advanced_after_claim_refuses_contact(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d); root=Path(d); other=root/"other"
            with patch.object(m.sport_state,"git",git):
                proof=a.claim("2026-12-31","1")
                a.verify_claim("2026-12-31",proof)
                unrelated=a.path/"untracked"
                unrelated.write_text("x")
                with self.assertRaisesRegex(m.Hold,"state-advanced"):
                    a.verify_claim("2026-12-31",proof)
                unrelated.unlink()
                git(root,"clone","-q","-b",m.BRANCH,str(remote),str(other))
                git(other,"config","user.name","Synthetic");git(other,"config","user.email","synthetic@example.invalid")
                (other/"other").write_text("x");git(other,"add","other");git(other,"commit","-qm","concurrent");git(other,"push","-q","origin",m.BRANCH)
                with self.assertRaisesRegex(m.Hold,"state-advanced"):
                    a.verify_claim("2026-12-31",proof)

    def test_live_state_advance_does_not_invalidate_claim_or_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d); root=Path(d); other=root/"live"
            with patch.object(m.sport_state,"git",git):
                proof=a.claim("2026-12-31","1")
                git(root,"clone","-q","-b",m.LIVE_BRANCH,str(remote),str(other))
                git(other,"config","user.name","Synthetic");git(other,"config","user.email","synthetic@example.invalid")
                (other/"ledger.json").write_text("live update")
                git(other,"add","ledger.json");git(other,"commit","-qm","live");git(other,"push","-q","origin",m.LIVE_BRANCH)
                live_after=git(other,"rev-parse","HEAD")
                a.verify_claim("2026-12-31",proof)
                a.save_receipt("2026-12-31",proof,{"attempts":14})
                self.assertEqual(git(other,"ls-remote","--heads","origin","refs/heads/"+m.LIVE_BRANCH).split()[0],live_after.strip())
                self.assertNotEqual(a.head(),live_after.decode().strip())
                self.assertNotIn(b"research/sap-handball",git(other,"ls-tree","-r","--name-only","HEAD"))

    def test_wrong_seed_with_live_files_refuses_claim(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,_=self.make(d)
            (a.path/"ledger.json").write_text("live")
            git(a.path,"add","ledger.json");git(a.path,"commit","-qm","wrong seed");git(a.path,"push","-q","origin",m.BRANCH)
            with patch.object(m.sport_state,"git",git):
                with self.assertRaisesRegex(m.Hold,"unexpected-state-files"):
                    a.claim("2026-12-31","1")
            self.assertFalse((a.path/m.ROOT).exists())

    def test_remote_advance_refuses_claim(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d); root=Path(d); other=root/"other"
            git(root,"clone","-q","-b",m.BRANCH,str(remote),str(other))
            git(other,"config","user.name","Synthetic");git(other,"config","user.email","synthetic@example.invalid")
            (other/"other").write_text("x");git(other,"add","other");git(other,"commit","-qm","concurrent");git(other,"push","-q","origin",m.BRANCH)
            with patch.object(m.sport_state,"git",git):
                with self.assertRaisesRegex(m.Hold,"state-advanced"):
                    a.claim("2026-12-31","1")
            self.assertFalse((a.path/m.ROOT).exists())


if __name__=="__main__":
    unittest.main()
