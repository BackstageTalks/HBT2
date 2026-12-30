"""Synthetic offline tests for the dispatch-only results path; no production data."""
from datetime import timedelta
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import hbt
import hbt_feed
import hbt_offer
import hbt_pulse
import hbt_settle
import hdb_update
from test_hbt_model import season
from test_hbt_offer import DAY, NOON, fixture, played, quote


class ResultsOnly(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.rows = season()
        self.quotes = [quote(1, 1.3, 12, 6), quote(2, 6, 9, 1.3, total={"line":60.5,"over":1.9,"under":1.9})]
        self.fixtures = [fixture(1,"t00","t11"), fixture(2,"t01","t05")]
        self.ledger, _ = hbt_offer.offer(self.rows, self.fixtures, self.quotes, NOON)
        self.assertEqual(len(self.ledger["picks"]), 2)
        self.write_rows(self.state/"scores.csv", self.rows)
        for name,value in {"fixtures.json":self.fixtures,"ledger.json":self.ledger,"quotes.json":self.quotes,
                           "teams.json":{},"usage.json":{"day":str(DAY.date()),"calls":19}}.items():
            (self.state/name).write_text(json.dumps(value))
        self.unchanged = {f:(self.state/f).read_bytes() for f in ("fixtures.json","quotes.json","teams.json","usage.json")}

    def write_rows(self,path,rows):
        hdb_update.save(path,[dict(r,start_utc=r["start_utc"].isoformat()) for r in rows])

    def strict(self):
        stack = mock.patch.multiple(hbt_offer,offer=mock.DEFAULT)
        self.addCleanup(stack.stop)
        stack.start()["offer"].side_effect=AssertionError("no offer")
        for module, name in ((hbt_feed,"run"),(hbt_pulse,"collect")):
            patch=mock.patch.object(module,name,side_effect=AssertionError("no paid provider call"))
            self.addCleanup(patch.stop);patch.start()

    def test_existing_official_final_no_paid_no_new_offer_and_no_missing_void(self):
        self.strict()
        self.write_rows(self.state/"scores.csv",played(self.rows,1,"t00","t11",33,20))
        # Even an old missing result must not be made void by this mode.
        when=DAY+timedelta(days=20)
        with mock.patch.object(hbt_feed,"load",return_value=([],[],{}, {"f2"})):
            report=hbt_settle.run(self.state,when,update=False)
        after=json.loads((self.state/"ledger.json").read_text())
        self.assertEqual(report["newly_settled"],{"picks":1,"forecasts":1})
        self.assertEqual(report["late"],["f2"])
        self.assertEqual(after["picks"][0]["result"],"win")
        self.assertNotIn("result",after["picks"][1])
        for k in ("forecasts","picks"):
            self.assertEqual(len(self.ledger[k]),len(after[k]))
            for old,new in zip(self.ledger[k],after[k]):
                self.assertEqual(old,{x:new[x] for x in old})
        self.assertTrue(all((self.state/f).read_bytes()==v for f,v in self.unchanged.items()))
        same=(self.state/"ledger.json").read_bytes()
        with mock.patch.object(hbt_feed,"load",return_value=([],[],{},set())):
            second=hbt_settle.run(self.state,when+timedelta(hours=1),update=False)
        self.assertEqual(second["newly_settled"],{"picks":0,"forecasts":0})
        self.assertEqual(same,(self.state/"ledger.json").read_bytes())

    def test_public_refresh_staged_and_provider_keys_scrubbed(self):
        self.strict()
        private=self.root/"private";private.mkdir()
        config=private/"config.json"; config.write_text("{}")
        (private/"teams.json").write_text("{}")
        keys={"HBT_RUNTIME_CONFIG":str(config),"SPORT_DATA_TOKEN":"synthetic-only","PULSE_HBTBT":"synthetic-only","RAPIDAPI_KEY":"synthetic-only"}
        def fake(cmd,**kwargs):
            self.assertEqual(cmd[1:3],["-m","hdb_update"])
            self.assertEqual(Path(cmd[cmd.index("--teams")+1]),private/"teams.json")
            self.assertFalse(set(keys)-{"HBT_RUNTIME_CONFIG"} & set(kwargs["env"]))
            p=Path(cmd[cmd.index("--scores")+1]);self.assertNotEqual(p.parent,self.state)
            self.write_rows(p,played(self.rows,1,"t00","t11",33,20))
            Path(cmd[cmd.index("--fixtures")+1]).write_text("[]")
            return subprocess.CompletedProcess(cmd,1,stdout=json.dumps({"failed":["invented source timeout"],"problems":[]}),stderr="")
        with mock.patch.dict(os.environ,keys),mock.patch.object(hbt_settle.subprocess,"run",side_effect=fake),mock.patch.object(hbt_feed,"load",return_value=([],[],{},set())):
            report=hbt_settle.run(self.state,DAY+timedelta(days=1))
        self.assertEqual(report["newly_settled"]["picks"],1)
        self.assertEqual(report["official_failures"],["invented source timeout"])
        self.assertEqual(len(hbt.scores(self.state/"scores.csv")),len(self.rows)+1)
        self.assertTrue(all((self.state/f).read_bytes()==v for f,v in self.unchanged.items()))

    def test_corrupt_refresh_does_not_replace_state(self):
        before={p.name:p.read_bytes() for p in self.state.iterdir()}
        def corrupt(state,target,only=()):
            p=target/"scores.csv";self.write_rows(p,self.rows[1:]);return p,{"failed":[],"problems":[]}
        with mock.patch.object(hbt_settle,"refresh",side_effect=corrupt),self.assertRaises(ValueError):
            hbt_settle.run(self.state,DAY+timedelta(days=1))
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.state.iterdir()})

    def test_malformed_official_report_no_state_write(self):
        self.strict()
        before={p.name:p.read_bytes() for p in self.state.iterdir()}
        with mock.patch.object(hbt_settle,"require_private_config"),mock.patch.object(hbt_settle.subprocess,"run",return_value=subprocess.CompletedProcess([],1,stdout="no JSON",stderr="")),self.assertRaises(ValueError):
            hbt_settle.run(self.state,DAY+timedelta(days=1))
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.state.iterdir()})

    def test_future_or_other_league_or_team_cannot_settle(self):
        future=played(self.rows,1,"t00","t11",33,20,start=DAY+timedelta(days=2))[-1]
        with mock.patch.object(hbt_feed,"load",side_effect=lambda folder,now,settlement: settlement.append(future)):
            report=hbt_settle.run(self.state,DAY+timedelta(days=1),update=False)
        self.assertEqual(report["newly_settled"],{"picks":0,"forecasts":0})
        real=played(self.rows,1,"t00","t11",33,20)[-1]
        for wrong in (dict(real,league="different"),dict(real,home_team_id="other")):
            with mock.patch.object(hbt_feed,"load",side_effect=lambda folder,now,settlement: settlement.append(wrong)),self.assertRaises(ValueError):
                hbt_settle.run(self.state,DAY+timedelta(days=1),update=False)

    def test_evening_reads_nothing_until_a_pick_should_be_over(self):
        start=min(hbt.utc(p["start_utc"]) for p in self.ledger["picks"])
        before={p.name:p.read_bytes() for p in self.state.iterdir()}
        self.strict()
        with mock.patch.object(hbt_settle,"refresh",side_effect=AssertionError("no request")):
            for when in (start-timedelta(hours=1),start+timedelta(minutes=79),start+timedelta(days=2)):
                self.assertIsNone(hbt_settle.evening(self.state,when))
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.state.iterdir()})

    def test_evening_reads_only_the_source_of_the_waiting_pick(self):
        start=max(hbt.utc(p["start_utc"]) for p in self.ledger["picks"])
        when,league=start+timedelta(hours=2),self.ledger["picks"][0]["league"]
        final=played(self.rows,1,"t00","t11",33,20)[-1]
        seen=[]
        def feed(folder,key,now,calls,opener=None,days=None):
            seen.append((calls,days)); return {"problem":None}
        with mock.patch.dict(os.environ,{"RAPIDAPI_KEY":"synthetic-only"}),mock.patch.object(hbt_settle,"OFFICIAL",set()), \
                mock.patch.object(hbt_feed,"run",side_effect=feed),mock.patch.object(hbt_settle,"refresh",side_effect=AssertionError("official")), \
                mock.patch.object(hbt_feed,"load",side_effect=lambda folder,now,settlement: settlement.append(final)):
            report=hbt_settle.evening(self.state,when)
        self.assertEqual(seen,[(hbt_settle.EVENING_CALLS,[start.date()])])
        self.assertEqual((report["newly_settled"]["picks"],report["feed_problem"]),(1,None))
        with mock.patch.object(hbt_settle,"OFFICIAL",{league}),mock.patch.object(hbt_feed,"run",side_effect=AssertionError("feed")), \
                mock.patch.object(hbt_feed,"load",return_value=None),mock.patch.object(hbt_settle,"refresh",return_value=(None,{"failed":[],"problems":[]})) as page, \
                mock.patch.object(hbt,"scores",return_value=self.rows):
            hbt_settle.evening(self.state,when)
        self.assertEqual(page.call_args.args[2],{league})
        self.assertTrue(report["changed"])

    def test_evening_publishes_a_corrected_result_too(self):
        def look(goals,when):
            with mock.patch.object(hbt_feed,"load",side_effect=lambda folder,now,settlement: settlement.append(played(self.rows,1,"t00","t11",*goals)[-1])):
                return hbt_settle.run(self.state,when,update=False)
        look((33,20),DAY+timedelta(hours=30))
        report=look((20,33),DAY+timedelta(hours=31))
        self.assertEqual((report["newly_settled"],report["changed"]),({"picks":0,"forecasts":0},True))
        self.assertFalse(look((20,33),DAY+timedelta(hours=32))["changed"])

    def test_verified_cached_final_settles_without_touching_feed(self):
        self.strict()
        cached=played(self.rows,2,"t01","t05",31,30)[-1]
        with mock.patch.object(hbt_feed,"load",side_effect=lambda folder,now,settlement: settlement.append(cached)):
            report=hbt_settle.run(self.state,DAY+timedelta(days=1),update=False)
        self.assertEqual(report["newly_settled"],{"picks":1,"forecasts":1})
        self.assertEqual(json.loads((self.state/"ledger.json").read_text())["picks"][1]["result"],"win")


if __name__ == "__main__":
    unittest.main()
