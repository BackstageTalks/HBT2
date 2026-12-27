"""Synthetic-only tests for the two bounded external HDB sources."""
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.message import Message
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import hbt_external_research as h

NOW = datetime(2030, 3, 10, 12, 0, tzinfo=timezone.utc)
DAY = "2030-03-08"


def env(**change):
    e={"GITHUB_REPOSITORY":h.CODE_REPO,"GITHUB_REF":"refs/heads/main",
       "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","GITHUB_RUN_ID":"12",
       "SPORT_SPLIT_ENABLED":"on","HBT_EXT_RESEARCH":"on","HBT_EXT_SOURCE":"apisports","HBT_EXT_MODE":"harvest",
       "HDB_KEY_CONFIRMED":"true","FREE_INCLUDED_CONFIRMED":"true","DATA_REPO":h.DATA_REPO,
       "HBT_EXT_DATE":DAY}
    e.update(change); return e


def broad_env(**change):
    e=env(HBT_EXT_SOURCE="broadage",BROADAGE_API_BASE="https://api.broadage.com",
          BROADAGE_SPANISH_TRIAL_CONFIRMED="true",BROADAGE_TOURNAMENT_ID="77",BROADAGE_REMAINING="12",
          BROADAGE_VERIFIED_UTC=NOW.isoformat(),BROADAGE_TRIAL_END_UTC=(NOW+timedelta(days=7)).isoformat())
    e.update(change); return e


def headers(left=80, minute_left=10, cap=100):
    x=Message()
    for k,v in (("x-ratelimit-requests-limit",cap),("x-ratelimit-requests-remaining",left),
                ("X-RateLimit-Limit",10),("X-RateLimit-Remaining",minute_left),("Content-Type","application/json")):
        x[k]=str(v)
    return x


def status(current=20):
    return {"get":"status","parameters":[],"errors":[],"results":1,
            "response":{"account":{"email":"synthetic-private-account@example.invalid"},
                        "subscription":{"plan":"Free","active":True},
                        "requests":{"current":current,"limit_day":100}}}


def api_row(eid=1):
    start=datetime(2030,3,8,10,0,tzinfo=timezone.utc)
    return {"id":eid,"date":start.isoformat(),"time":"10:00","timestamp":int(start.timestamp()),"timezone":"UTC",
            "status":{"short":"FT","long":"Finished"},"country":{"name":"Inventedland"},
            "league":{"id":7,"season":2029,"name":"Invented league"},
            "teams":{"home":{"id":11,"name":"Synthetic A"},"away":{"id":12,"name":"Synthetic B"}},
            "scores":{"home":30,"away":24},
            "periods":{"first":{"home":15,"away":12},"second":{"home":15,"away":12}}}


def api_body(*rows):
    return {"get":"games","parameters":{"date":DAY,"timezone":"UTC"},"errors":[],"results":len(rows),"response":list(rows)}


def broad_row(eid=1):
    return {"id":eid,"date":"08/03/2030 10:00:00","status":{"id":5,"shortName":"FT","name":"Full Time"},
            "tournament":{"id":77,"name":"Spanish Men's 1st League"},"stage":{"id":8},
            "homeTeam":{"id":11,"name":"Synthetic A","score":{"regular":30,"halfTime":15,"current":30}},
            "awayTeam":{"id":12,"name":"Synthetic B","score":{"regular":24,"halfTime":12,"current":24}}}


class Response:
    def __init__(self,url,body,header=None):
        self.target=url; self.status=200; self.headers=header or headers()
        self.raw=io.BytesIO(h.json_bytes(body))
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def geturl(self):return self.target
    def read(self,n):return self.raw.read(n)


class FakeOpener:
    def __init__(self,result):self.result=result;self.requests=[]
    def open(self,request,timeout):
        self.requests.append(request)
        if isinstance(self.result,Exception):raise self.result
        return Response(request.full_url,self.result)


class MemoryArchive:
    def __init__(self,fail_reserve=False,fail_save=False):
        self.log=[];self.fail_reserve=fail_reserve;self.fail_save=fail_save;self.payload=None;self.receipt=None
    def reserve(self,spec,now,remaining):
        self.log.append(("reserve",spec.source,spec.target,remaining))
        if self.fail_reserve:raise h.Hold("already-claimed")
        return {"source":spec.source,"target":spec.target,"consumption_day":now.date().isoformat()}
    def save(self,spec,record,receipt,payload=None):
        self.log.append(("save",))
        if self.fail_save:raise h.Hold("state-advanced")
        self.receipt=receipt;self.payload=payload


class ConfigTest(unittest.TestCase):
    def test_explicit_source_assigned_and_manual_only(self):
        for bad in ({"HBT_EXT_SOURCE":"select"},{"HDB_KEY_CONFIRMED":"false"},
                    {"HBT_EXT_RESEARCH":"off"},{"SPORT_SPLIT_ENABLED":""},
                    {"GITHUB_EVENT_NAME":"pull_request"},{"GITHUB_REF":"refs/heads/dev"},
                    {"GITHUB_RUN_ATTEMPT":"2"},{"DATA_REPO":"BackstageTalks/TTBT"},
                    {"FREE_INCLUDED_CONFIRMED":"false"},{"HBT_EXT_DATE":"2030-03-10"}):
            with self.assertRaises(h.Hold):h.config(env(**bad),NOW)
        self.assertEqual(h.config(env(),NOW).source,"apisports")

    def test_api_proof_needs_no_private_repo_and_no_date(self):
        self.assertEqual(h.config(env(HBT_EXT_MODE="proof",HBT_EXT_DATE="",DATA_REPO="",FREE_INCLUDED_CONFIRMED="false"),NOW).mode,"proof")
        with self.assertRaises(h.Hold):h.config(env(HBT_EXT_MODE="proof"),NOW)
        with self.assertRaisesRegex(h.Hold,"broadage-dashboard-proof-required"):
            h.config(broad_env(HBT_EXT_MODE="proof",HBT_EXT_DATE=""),NOW)

    def test_entitlement_recency_expiry_scope_and_range(self):
        self.assertEqual(h.config(broad_env(),NOW).broadage_tournament,"77")
        for bad in ({"BROADAGE_SPANISH_TRIAL_CONFIRMED":"false"},{"BROADAGE_REMAINING":"0"},
                    {"BROADAGE_TOURNAMENT_ID":"../bad"},{"BROADAGE_VERIFIED_UTC":(NOW-timedelta(minutes=11)).isoformat()},
                    {"BROADAGE_VERIFIED_UTC":(NOW+timedelta(seconds=1)).isoformat()},
                    {"BROADAGE_TRIAL_END_UTC":NOW.isoformat()},
                    {"BROADAGE_TRIAL_END_UTC":(NOW+timedelta(days=32)).isoformat()},
                    {"HBT_EXT_DATE":"2030-03-02"}):
            with self.assertRaises(h.Hold):h.config(broad_env(**bad),NOW)

    def test_broadage_host_not_arbitrary(self):
        self.assertEqual(h.broadage_base("https://api.broadage.com/v2/"),"https://api.broadage.com/v2")
        for url in ("http://api.broadage.com","https://api.broadage.com.evil.invalid","https://evil.invalid",
                    "https://api.broadage.com@evil.invalid","https://api.broadage.com:444",
                    "https://account.broadage.com","https://api.broadage.com/a/../b",
                    "https://api.broadage.com/%2e%2e","https://api.broadage.com?next=x",
                    "https://api.broadage.com#token","https://1.2.3.4"):
            with self.assertRaises(h.Hold):h.broadage_base(url)


class QuotaTest(unittest.TestCase):
    def test_api_free_exact_proof(self):
        self.assertEqual(h.api_free_proof(status(),headers()),80)
        for plan in ("PRO","Free trial",None):
            b=status();b["response"]["subscription"]["plan"]=plan
            with self.assertRaises(h.Hold):h.api_free_proof(b,headers())
        b=status();b["response"]["subscription"]["active"]=False
        with self.assertRaises(h.Hold):h.api_free_proof(b,headers())
        b=status();b["response"]["requests"]["limit_day"]=1000
        with self.assertRaises(h.Hold):h.api_free_proof(b,headers(cap=1000))

    def test_quota_conflict_and_no_headroom_hold(self):
        for b,header in ((status(99),headers(1)),(status(20),headers(79)),(status(),headers(minute_left=0)),
                         (status(),headers(cap=101)),(status(),Message())):
            with self.assertRaises(h.Hold):h.api_free_proof(b,header)

    def test_duplicate_quota_header_hold(self):
        v=headers();v["x-ratelimit-requests-limit"]="100"
        with self.assertRaises(h.Hold):h.api_free_proof(status(),v)


class MatchTest(unittest.TestCase):
    def test_api_final_and_explicit_periods(self):
        spec=h.config(env(),NOW)
        r,n=h.normalize(spec,api_body(api_row()))
        self.assertEqual((len(r),n),(1,0))
        self.assertEqual((r[0]["final_home"],r[0]["halves"]["home_h2"]),(30,15))
        self.assertIsNone(r[0]["canonical_event_id"])
        self.assertEqual(r[0]["halves_source"],"provider-periods")

    def test_api_status_timestamp_envelope_and_held_halves(self):
        spec=h.config(env(),NOW)
        for change in ({"timezone":"Europe/Paris"},{"timestamp":0},{"status":{"short":"AP","long":"After Penalties"}},
                       {"status":{"short":"AET","long":"After Extra Time"}},{"status":{"short":"AW","long":"Awarded"}},
                       {"date":"2030-03-09T10:00:00+00:00"}):
            self.assertEqual(h.normalize(spec,api_body(dict(api_row(),**change))),([],1))
        bad=api_row();bad["periods"]["second"]["home"]=14
        r,n=h.normalize(spec,api_body(bad))
        self.assertIsNone(r[0]["halves"])
        b=api_body(api_row());b["results"]=2
        with self.assertRaises(h.Hold):h.normalize(spec,b)
        b=api_body(api_row());b["paging"]={"current":1,"total":2}
        with self.assertRaises(h.Hold):h.normalize(spec,b)
        b=api_body(api_row());b["parameters"]["date"]="2030-03-07"
        with self.assertRaises(h.Hold):h.normalize(spec,b)

    def test_duplicate_id_and_fixture_with_different_ids_quarantine(self):
        spec=h.config(env(),NOW)
        self.assertEqual(h.normalize(spec,api_body(api_row(),api_row())),([],2))
        self.assertEqual(h.normalize(spec,api_body(api_row(1),api_row(2))),([],2))
        row=api_row(2);row["teams"]["home"],row["teams"]["away"]=row["teams"]["away"],row["teams"]["home"]
        self.assertEqual(h.normalize(spec,api_body(api_row(1),row)),([],2))

    def test_broadage_exact_final_and_derived_halves(self):
        spec=h.config(broad_env(),NOW)
        r,n=h.normalize(spec,[broad_row()])
        self.assertEqual((len(r),n),(1,0))
        self.assertEqual(r[0]["halves"]["home_h2"],15)
        self.assertEqual(r[0]["halves_source"],"derived-regular-minus-provider-halftime")
        row=broad_row();row["homeTeam"]["score"]["halfTime"]=31
        r,n=h.normalize(spec,[row]);self.assertIsNone(r[0]["halves"])

    def test_broadage_wrong_trial_and_ambiguous_regulation(self):
        spec=h.config(broad_env(),NOW)
        for tournament in ({"id":99,"name":"Spanish Men's 1st League"},{"id":77,"name":"Spanish Women's 1st League"},{"id":77,"name":"Spanish 3rd League"}):
            row=dict(broad_row(),tournament=tournament)
            with self.assertRaisesRegex(h.Hold,"outside-confirmed-trial"):h.normalize(spec,[row])
        row=broad_row();row["homeTeam"]["score"]["current"]=33
        self.assertEqual(h.normalize(spec,[row]),([],1))
        row=broad_row();row["status"]["id"]=7
        self.assertEqual(h.normalize(spec,[row]),([],1))


class TransportTest(unittest.TestCase):
    def test_exact_urls_and_only_selected_header(self):
        a=h.config(env(),NOW);o=FakeOpener(api_body())
        h.Transport(a,"synthetic-api-only",o)("results",h.Stats())
        req=o.requests[0]
        self.assertEqual(req.full_url,"https://v1.handball.api-sports.io/games?date=2030-03-08&timezone=UTC")
        self.assertEqual(req.get_header("X-apisports-key"),"synthetic-api-only")
        self.assertIsNone(req.get_header("Ocp-apim-subscription-key"))
        b=h.config(broad_env(),NOW);o=FakeOpener([])
        h.Transport(b,"synthetic-broadage-only",o)("results",h.Stats())
        req=o.requests[0]
        self.assertEqual(req.full_url,"https://api.broadage.com/handball/match/list/results?date=08%2F03%2F2030")
        self.assertEqual(req.get_header("Ocp-apim-subscription-key"),"synthetic-broadage-only")
        self.assertIsNone(req.get_header("X-apisports-key"))
        self.assertEqual(req.get_header("Languageid"),"2")
        with self.assertRaises(h.Hold):h.Transport(b,"synthetic-broadage-only",o)("status",h.Stats())

    def test_missing_and_http_error_safe(self):
        spec=h.config(env(),NOW)
        for value in (None,""," "):
            with self.assertRaisesRegex(h.Hold,"missing-key"):h.Transport(spec,value,FakeOpener({}))
        t=h.Transport(spec,"synthetic-only",FakeOpener(HTTPError("https://example.invalid",401,"raw-private",{},None)))
        stats=h.Stats()
        with self.assertRaisesRegex(h.Hold,"http-error"):t("status",stats)
        self.assertEqual(stats.http_status,401)

    def test_workflow_selects_exactly_one_and_no_PR_trigger(self):
        workflow=(Path(__file__).parent/".github/workflows/external-results-research.yml").read_text()
        self.assertIn("workflow_dispatch:",workflow)
        self.assertNotIn("pull_request:",workflow);self.assertNotIn("schedule:",workflow)
        self.assertIn("vars.HBT_EXT_RESEARCH == 'on'",workflow)
        self.assertEqual(workflow.count("secrets.HBT_APISPORTS_KEY"),1)
        self.assertEqual(workflow.count("secrets.HBT_BROADAGE_KEY"),1)
        self.assertNotIn("secrets.ASH_",workflow);self.assertNotIn("secrets.PULSE_PRO",workflow)


class RunTest(unittest.TestCase):
    def test_api_proof_no_state_data_call_or_account_details_saved(self):
        spec=h.config(env(HBT_EXT_MODE="proof",HBT_EXT_DATE=""),NOW)
        calls=[]
        def get(route,stats):
            calls.append(route);return status(),h.json_bytes(status()),headers()
        stats=h.Stats()
        self.assertEqual(h.run(spec,get,None,stats,clock=lambda:NOW),"ok")
        self.assertEqual((calls,stats.calls,stats.remaining),(["status"],0,80))

    def test_api_durable_reserve_before_single_results_and_private_normalized_only(self):
        spec=h.config(env(),NOW);a=MemoryArchive();calls=[]
        def get(route,stats):
            calls.append(route)
            if route=="status":return status(),h.json_bytes(status()),headers()
            self.assertEqual(a.log[-1][0],"reserve")
            b=api_body(api_row());return b,h.json_bytes(b),headers(79)
        stats=h.Stats()
        self.assertEqual(h.run(spec,get,a,stats,clock=lambda:NOW),"ok")
        self.assertEqual(calls,["status","results"])
        self.assertEqual((stats.calls,stats.finalized,stats.halves),(1,1,1))
        p=json.loads(gzip.decompress(a.payload))
        self.assertNotIn("provider",p);self.assertNotIn("account",p)
        self.assertEqual(p["normalized"][0]["canonical_event_id"],None)
        self.assertEqual(a.receipt["remaining_observed"],79)
        self.assertEqual(a.receipt["remaining_kind"],"remote-after")

    def test_reserve_fail_and_quota_drift_never_continue(self):
        spec=h.config(env(),NOW);calls=[]
        def get(route,stats):
            calls.append(route)
            if route=="status":return status(),h.json_bytes(status()),headers()
            b=api_body(api_row());return b,h.json_bytes(b),headers(78)
        a=MemoryArchive(fail_reserve=True)
        with self.assertRaises(h.Hold):h.run(spec,get,a,h.Stats(),clock=lambda:NOW)
        self.assertEqual(calls,["status"])
        calls.clear();a=MemoryArchive()
        self.assertEqual(h.run(spec,get,a,h.Stats(),clock=lambda:NOW),"hold")
        self.assertEqual(calls,["status","results"])
        self.assertEqual(a.receipt["reason"],"quota-delta-unverified")
        self.assertIsNone(a.payload)

    def test_save_failure_never_reports_archived_counts(self):
        spec=h.config(env(),NOW);a=MemoryArchive(fail_save=True)
        def get(route,stats):
            if route=="status":return status(),h.json_bytes(status()),headers()
            b=api_body(api_row());return b,h.json_bytes(b),headers(79)
        stats=h.Stats()
        with self.assertRaises(h.Hold):h.run(spec,get,a,stats,clock=lambda:NOW)
        self.assertEqual((stats.calls,stats.finalized,stats.halves,stats.held),(1,0,0,0))

    def test_api_stale_quota_proof_stops_after_durable_claim(self):
        spec=h.config(env(),NOW);a=MemoryArchive();calls=[]
        def get(route,stats):
            calls.append(route);return status(),h.json_bytes(status()),headers()
        times=iter([NOW,NOW+timedelta(seconds=1),NOW+timedelta(seconds=61)])
        self.assertEqual(h.run(spec,get,a,h.Stats(),clock=lambda:next(times)),"hold")
        self.assertEqual(calls,["status"])
        self.assertFalse(a.receipt["attempted"])
        self.assertEqual(a.receipt["reason"],"quota-proof-stale")

    def test_broadage_single_verified_request_no_guessed_proof(self):
        spec=h.config(broad_env(),NOW);a=MemoryArchive();calls=[]
        def get(route,stats):
            calls.append(route);self.assertEqual(a.log[-1][0],"reserve")
            b=[broad_row()];return b,h.json_bytes(b),headers()
        stats=h.Stats()
        self.assertEqual(h.run(spec,get,a,stats,clock=lambda:NOW),"ok")
        self.assertEqual(calls,["results"])
        self.assertEqual((stats.calls,stats.proof_calls),(1,0))
        self.assertNotIn("remaining_observed",a.receipt)
        self.assertEqual(stats.remaining_kind,"dashboard-before")
        # Attestation ages out during private claim setup: no paid call.
        moments=iter([NOW,NOW+timedelta(minutes=11)])
        a=MemoryArchive();calls.clear()
        self.assertEqual(h.run(spec,get,a,h.Stats(),clock=lambda:next(moments)),"hold")
        self.assertFalse(calls);self.assertFalse(a.receipt["attempted"])

    def test_main_success_for_selected_provider_and_mode(self):
        for values, expected in ((env(HBT_EXT_MODE="proof", HBT_EXT_DATE=""), ["status"]),
                                 (env(), ["status","results"]),
                                 (broad_env(), ["results"])):
            calls=[];a=MemoryArchive();out=io.StringIO()
            actual_config=h.config;actual_run=h.run
            def get(route,stats):
                calls.append(route)
                self.assertNotIn("HBT_EXT_SELECTED_KEY",h.os.environ)
                body=status() if route=="status" else ([broad_row()] if values["HBT_EXT_SOURCE"]=="broadage" else api_body(api_row()))
                return body,h.json_bytes(body),headers(79 if route=="results" else 80)
            def transport(spec,key):
                self.assertEqual(key,"synthetic-selected-only")
                self.assertEqual(spec.source,values["HBT_EXT_SOURCE"])
                self.assertNotIn("HBT_EXT_SELECTED_KEY",h.os.environ)
                return get
            def archive(path):
                self.assertNotIn("HBT_EXT_SELECTED_KEY",h.os.environ)
                return a
            def run(spec,get,archive,stats):
                return actual_run(spec,get,archive,stats,clock=lambda:NOW)
            with patch.dict("os.environ",dict(values,HBT_EXT_SELECTED_KEY="synthetic-selected-only"),clear=True),patch.object(h,"config",side_effect=lambda e,n:actual_config(e,NOW)),patch.object(h,"Transport",side_effect=transport),patch.object(h,"PrivateArchive",side_effect=archive) as private,patch.object(h,"run",side_effect=run),redirect_stdout(out):
                self.assertEqual(h.main(),0)
                self.assertEqual(private.call_count,int(values["HBT_EXT_MODE"]=="harvest"))
            self.assertEqual(calls,expected)
            self.assertNotIn("synthetic-selected-only",out.getvalue())
            self.assertNotIn("synthetic-private-account",out.getvalue())
            self.assertEqual(a.payload is not None,values["HBT_EXT_MODE"]=="harvest")

    def test_main_missing_or_arbitrary_failure_leaks_nothing(self):
        values=env(HBT_EXT_MODE="proof",HBT_EXT_DATE="")
        for extra in ({},{"HBT_EXT_SELECTED_KEY":"synthetic-private-key"}):
            out=io.StringIO()
            with patch.dict("os.environ",dict(values,**extra),clear=True),patch.object(h,"config",return_value=h.config(values,NOW)),patch.object(h,"Transport",side_effect=ValueError("private-error")) as t,redirect_stdout(out):
                self.assertEqual(h.main(),1)
            self.assertNotIn("synthetic-private-key",out.getvalue());self.assertNotIn("private-error",out.getvalue())
            if not extra:t.assert_not_called()


class LocalArchiveTest(unittest.TestCase):
    def make(self,tmp):
        root=Path(tmp);remote=root/"remote.git";work=root/"state"
        def git(p,*args,authenticated=False):
            return subprocess.run(["git","-C",str(p),*args],check=True,capture_output=True).stdout
        git(root,"init","--bare","-q",str(remote));git(root,"init","-q","-b",h.BRANCH,str(work))
        git(work,"remote","add","origin",str(remote));git(work,"config","user.name","Synthetic");git(work,"config","user.email","synthetic@example.invalid")
        (work/"ledger.json").write_text("[]\n");git(work,"add","ledger.json");git(work,"commit","-qm","fixture");git(work,"push","-q","origin",h.BRANCH)
        a=h.PrivateArchive.__new__(h.PrivateArchive);a.path=work;a.remote=str(remote)
        a.remote_sha=lambda:git(work,"ls-remote","--heads","origin","refs/heads/"+h.BRANCH).decode().split("\t")[0]
        return a,git,remote

    def test_exact_claim_marker_and_source_independence(self):
        spec=h.config(env(),NOW);b=h.config(broad_env(),NOW)
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d);initial=git(a.path,"show","HEAD:ledger.json")
            with patch.object(h.sport_state,"git",git):
                record=a.reserve(spec,NOW,80)
                claim,marker,receipt,payload=h.paths(spec,NOW.date().isoformat())
                self.assertEqual(git(a.path,"show","HEAD:"+str(claim)),git(a.path,"show","HEAD:"+str(marker)))
                self.assertEqual(a.remote_sha(),a.head())
                rec={k:record[k] for k in ("schema","source","scope","target","run","consumption_day")}
                rec.update(status="ok",attempted=True,sha256=hashlib.sha256(b"example").hexdigest())
                with self.assertRaisesRegex(h.Hold,"invalid-receipt"):
                    a.save(spec,record,dict(rec,sha256="wrong"),b"example")
                a.save(spec,record,rec,b"example")
                self.assertEqual(git(a.path,"show","HEAD:ledger.json"),initial)
                self.assertEqual(git(a.path,"show","HEAD:"+str(payload)),b"example")
                with self.assertRaisesRegex(h.Hold,"already-claimed"):a.reserve(spec,NOW,79)
                different=h.config(env(HBT_EXT_DATE="2030-03-09"),NOW)
                with self.assertRaisesRegex(h.Hold,"already-claimed"):a.reserve(different,NOW,79)
                # Same date cannot be retried on another UTC day.
                with self.assertRaisesRegex(h.Hold,"already-claimed"):a.reserve(spec,NOW+timedelta(days=1),80)
                a.reserve(b,NOW,12)
                self.assertEqual(git(a.path,"show","HEAD:ledger.json"),initial)

    def test_remote_change_stops_before_claim(self):
        spec=h.config(env(),NOW)
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d)
            other=Path(d)/"other";git(Path(d),"clone","-q","-b",h.BRANCH,str(remote),str(other))
            git(other,"config","user.name","Synthetic");git(other,"config","user.email","synthetic@example.invalid")
            (other/"other").write_text("x");git(other,"add","other");git(other,"commit","-qm","concurrent");git(other,"push","-q","origin",h.BRANCH)
            with patch.object(h.sport_state,"git",git):
                with self.assertRaisesRegex(h.Hold,"state-advanced"):a.reserve(spec,NOW,80)
            self.assertFalse((a.path/h.ROOT).exists())


if __name__=="__main__":
    unittest.main()
