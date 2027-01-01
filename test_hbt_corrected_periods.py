"""Synthetic-only tests; no private match identities, scores or credentials."""
import copy
import hashlib
import json
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock

import hbt_corrected_periods as c
from hbt_feed import corrected
from hbt_period_enrichment import enriched

NOW=datetime(2027,1,1,tzinfo=timezone.utc)

def fixture():
    item={"id":"1001","file":"league-a-2026.csv","league":"league-a","start_utc":"2026-09-10T12:00:00.000Z",
          "home_id":"101","away_id":"102","raw_score":"31-25","score":"32-25","old_first":"","old_second":"",
          "first":"15-11","second":"17-14","protocol_url":"https://example.invalid/protocol.pdf",
          "protocol_sha256":"a"*64,"protocol_match_number":"1","raw_blob":"b"*40,"correction_blob":"c"*40,
          "source_state_sha":"d"*40}
    raw={item["id"]:{"id":item["id"],"start_utc":item["start_utc"],"home_id":item["home_id"],"away_id":item["away_id"],
                     "status":"Finished","score":item["raw_score"],"first":"","second":""}}
    fixes={item["id"]:{"league":item["league"],"start_utc":item["start_utc"],"was":item["raw_score"],"score":item["score"],
                       "proof":[item["protocol_url"]]}}
    return item,raw,fixes

def parsed(item):
    raw=(json.dumps({"schema":1,"records":[item]},sort_keys=True,separators=(",",":"))+"\n").encode()
    return c.parse_verified(raw,hashlib.sha256(raw).hexdigest())

class CorrectedPeriodTests(unittest.TestCase):
    def apply(self,item,raw,fixes,verified=None,filename=None,league=None,now=NOW,duplicates=()):
        league=league or item["league"]
        fixed=corrected(raw,league,fixes)
        return c.enrich_corrected(raw,fixed,filename or item["file"],league,fixes,parsed(item) if verified is None else verified,now,duplicates)
    def test_exact_null_only(self):
        item,raw,fixes=fixture();old=copy.deepcopy(raw); old_fixes=copy.deepcopy(fixes)
        out=self.apply(item,raw,fixes)
        self.assertEqual(out[item["id"]]["score"],item["score"])
        self.assertEqual(out[item["id"]]["first"],item["first"])
        self.assertEqual(out[item["id"]]["second"],item["second"])
        self.assertEqual(raw,old);self.assertEqual(fixes,old_fixes)
        self.assertEqual(out,self.apply(item,raw,fixes))
    def test_default_off_and_unpinned(self):
        item,raw,fixes=fixture();out=self.apply(item,raw,fixes,verified={})
        self.assertEqual(out[item["id"]]["score"],item["score"])
        self.assertEqual(out[item["id"]]["first"],"")
        with patch.object(Path,"read_bytes",side_effect=AssertionError("OFF must not read")):
            self.assertEqual(c.load_verified(Path("unused")), {})
        sample=(json.dumps({"schema":1,"records":[item]})+"\n").encode()
        with self.assertRaises(ValueError):c.parse_verified(sample)
    def test_only_one_record(self):
        item,raw,fixes=fixture()
        for value in ({"schema":1,"records":[item,item]},{"schema":1,"records":[]},{"schema":True,"records":[item]}):
            encoded=json.dumps(value).encode()
            with self.assertRaises(ValueError):c.parse_verified(encoded,hashlib.sha256(encoded).hexdigest())
    def test_changed_raw_identity(self):
        item,raw,fixes=fixture();eid=item["id"]
        for field,value in (("home_id","999"),("away_id","999"),("start_utc","2026-09-10T13:00:00.000Z"),
                           ("score","30-25"),("status","Awarded"),("first","15-10"),("second","16-15")):
            bad=copy.deepcopy(raw);bad[eid][field]=value
            out=self.apply(item,bad,fixes)
            self.assertEqual(out,corrected(bad,item["league"],fixes))
    def test_wrong_file_league_duplicate_and_future(self):
        item,raw,fixes=fixture()
        for kwargs in ({"filename":"other-2026.csv"},{"league":"other"},{"duplicates":{item["id"]}},
                       {"now":datetime(2026,1,1,tzinfo=timezone.utc)},{"now":datetime(2027,1,1)}):
            out=self.apply(item,raw,fixes,**kwargs)
            self.assertEqual(out[item["id"]]["first"],"")
    def test_wrong_correction_proof(self):
        item,raw,fixes=fixture(); eid=item["id"]
        for field,value in (("proof",[]),("score","33-25"),("was","30-25"),("start_utc","2026-09-10T13:00:00.000Z")):
            bad=copy.deepcopy(fixes);bad[eid][field]=value
            self.assertEqual(self.apply(item,raw,bad),corrected(raw,item["league"],bad))
    def test_invalid_arithmetic(self):
        item,raw,fixes=fixture()
        for k,v in (("first","15-12"),("second","17-15"),("second","-1-3"),("old_first","1-1"),("home_id","102")):
            bad=dict(item,**{k:v})
            with self.assertRaises(ValueError):parsed(bad)
    def test_other_corrected_and_disputed_matches_stay_held(self):
        item,raw,fixes=fixture()
        # One other already approved FT correction with unverified old halves,
        # and a third disputed event without an approved correction.
        for eid in ("1002","1003"):
            raw[eid]=dict(raw[item["id"]],id=eid,first="14-12",second="17-13")
        fixes["1002"]=dict(fixes[item["id"]])
        out=self.apply(item,raw,fixes)
        self.assertEqual(out["1002"]["score"],item["score"])
        self.assertEqual((out["1002"]["first"],out["1002"]["second"]),("",""))
        self.assertEqual(out["1003"],raw["1003"])
        # Generic correction overlay remains blocked even if another row has a well-formed candidate.
        ordinary={k:item[k] for k in ("file","start_utc","home_id","away_id","score","old_first","old_second","first","second")}
        ordinary["evidence_blob"]="e"*40
        self.assertEqual(enriched(out,item["file"],{"1002":ordinary},NOW,fixes)["1002"],out["1002"])
    def test_no_overwrite_if_provider_recovers(self):
        item,raw,fixes=fixture();eid=item["id"]
        raw[eid].update(score=item["score"],first=item["first"],second=item["second"])
        self.assertEqual(self.apply(item,raw,fixes),raw)
    def test_manifest_symlink_and_invalid(self):
        folder=MagicMock()
        path=folder.__truediv__.return_value
        path.is_file.return_value=True;path.is_symlink.return_value=True
        with self.assertWarns(RuntimeWarning): self.assertEqual(c.load_verified(folder,True),{})
        path.read_bytes.assert_not_called()
        path.is_symlink.return_value=False;path.stat.return_value.st_size=5;path.read_bytes.return_value=b"wrong"
        with self.assertWarns(RuntimeWarning):self.assertEqual(c.load_verified(folder,True),{})
