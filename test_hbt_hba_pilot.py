import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
import hbt_hba_pilot as m

NOW=datetime(2026,12,31,11,tzinfo=timezone.utc)
def proof(used=10,**kw):
    d=dict(plan="free",per_day=50,per_minute=10,all_endpoints=False,calls_today=used,results_from="2026-12-30",resets_at="2027-01-01T00:00:00Z")
    d.update(kw);return {"data":d}
def page(rows, p=1, nxt=None):
    return {"data":rows,"meta":{"page":p,"count":len(rows),"next_page":nxt}}
def row(**kw):
    d=dict(id="mt_abc",status="finished",decided_by="full_time",discipline="indoor",competition={"id":"cp_abc","kind":"league"},home={"team_id":"tm_abc","name":"A","goals":25,"ht":12},away={"team_id":"tm_xyz","name":"B","goals":30,"ht":13},date_utc="2026-12-30T12:00:00Z",kickoff_local="2026-12-30T13:00:00+01:00")
    d.update(kw);return d

class Pilot(unittest.TestCase):
    def test_usage_free(self): self.assertEqual(m.usage(proof(),NOW),10)
    def test_paid_rejected(self):
        with self.assertRaises(m.Stop):m.usage(proof(plan="archive"),NOW)
    def test_quota(self):
        with self.assertRaises(m.Stop):m.usage(proof(45),NOW)
    def test_date_scope(self):
        with self.assertRaises(m.Stop):m.usage(proof(results_from=None),NOW)
    def test_no_rate(self):
        with self.assertRaises(m.Stop):m.usage(proof(per_minute=None),NOW)
    def test_date_only(self):
        self.assertEqual(m.result_candidate(row(kickoff_local=None),NOW.date().replace(day=30),{}),("date_only",0))
    def test_match(self):
        r=row(); index={(m.instant(r["date_utc"]),"a","b"):[{"score":"25-30","first":"","second":""}]}
        self.assertEqual(m.result_candidate(r,NOW.date().replace(day=30),index),("name_time_score_gap",2))
        index[next(iter(index))][0]["overlay_held"]=True
        self.assertEqual(m.result_candidate(r,NOW.date().replace(day=30),index),("existing_overlay_held",0))
    def test_local_league_age_discipline_guard(self):
        r=row(); index={(m.instant(r["date_utc"]),"a","b"):[{"score":"25-30","first":"","second":""}]}
        for age in (None,"senior"):
            r["competition"]["age_group"]=age
            self.assertEqual(m.result_candidate(r,NOW.date().replace(day=30),index),("name_time_score_gap",2))
        r["competition"]["age_group"]="u18"
        self.assertEqual(m.result_candidate(r,NOW.date().replace(day=30),index),("ineligible",0))
        r["competition"].update(age_group=None,kind="cup")
        self.assertEqual(m.result_candidate(r,NOW.date().replace(day=30),index),("ineligible",0))
        r["competition"]["kind"]="league";r["discipline"]="beach"
        self.assertEqual(m.result_candidate(r,NOW.date().replace(day=30),index),("ineligible",0))
    def test_conflict(self):
        r=row(); index={(m.instant(r["date_utc"]),"a","b"):[{"score":"25-30","first":"15-13","second":""}]}
        self.assertEqual(m.result_candidate(r,NOW.date().replace(day=30),index),("period_conflict",0))
    def test_cap(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);(p/"league-2026.csv").write_text("id,status,start_utc,home,away,score,first,second\n")
            seen=[]
            def get(path,params):
                seen.append(path)
                if path=="/v1/usage":return proof(10 if len(seen)==1 else 16)
                if path=="/v1/results/yesterday":
                    self.assertEqual(params,{"per_page":50,"page":params["page"],"kind":"league","discipline":"indoor"})
                    return page([row()],params["page"],2 if params["page"]==1 else 3)
                return page([])
            out=m.run(get,p,NOW)
            self.assertEqual(out["data_calls"],6);self.assertEqual(out["canonical_ready"],0)
            self.assertTrue(out["results_partial"]);self.assertEqual(len(seen),8)
    def test_no_feed(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(m.Stop):m.feed_index(Path(t))
    def test_fail_closed_after_denial(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);(p/"league-2026.csv").write_text("id,status,start_utc,home,away,score,first,second\n")
            seen=[]
            def get(path,params):
                seen.append(path)
                if path=="/v1/usage":return proof(10)
                raise m.Stop("http_403")
            with self.assertRaises(m.Stop):m.run(get,p,NOW)
            self.assertEqual(len(seen),2)
    def test_unauthorized_path(self):
        with self.assertRaises(m.Stop):m.transport("test","/v1/anything",{})
    def test_same_context_distinct_native_id_held(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);(p/"league-2026.csv").write_text("id,status,start_utc,home,away,score,first,second\n")
            seen=[]
            def get(path,params):
                seen.append(path)
                if path=="/v1/usage":return proof(10 if len(seen)==1 else 15)
                if path=="/v1/results/yesterday":return page([row(),row(id="mt_other")])
                return page([])
            out=m.run(get,p,NOW)
            self.assertEqual(out["classification"],{"duplicate_context":2})
            self.assertEqual(out["candidate_missing_half_cells"],0)
    def test_metadata_duplicate_held(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);(p/"league-2026.csv").write_text("id,status,start_utc,home,away,score,first,second\n")
            seen=[]
            def get(path,params):
                seen.append(path)
                if path=="/v1/usage":return proof(10 if len(seen)==1 else 15)
                if path=="/v1/results/yesterday":return page([])
                r={"competition_id":"cp_foo","country":params["country"],"discipline":"indoor","season":"2020/21","results":99,"half_time_pct":100}
                return page([r,r])
            out=m.run(get,p,NOW)
            self.assertEqual(out["history_metadata_2020_21"]["no"]["held"],2)
            self.assertEqual(out["history_metadata_2020_21"]["no"]["provider_results"],0)
