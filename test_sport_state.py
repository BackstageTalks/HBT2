"""Offline-only transport checks using invented state and a local bare repository."""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sport_state as s


class Transport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.addCleanup(patch.stopall)
        patch.object(s, "STATE", self.state).start()
        patch.dict(os.environ, DATA_REPO="BackstageTalks/Fictional-Data",
                   SPORT_DATA_TOKEN="synthetic-not-a-token", GITHUB_REPOSITORY=s.CODE_REPO,
                   GITHUB_EVENT_NAME="workflow_dispatch").start()

    def test_requires_exact_repo_and_not_pr(self):
        self.assertEqual(s.credentials()[0], "BackstageTalks/Fictional-Data")
        for extra in (
            {"GITHUB_EVENT_NAME":"pull_request"},
            {"GITHUB_EVENT_NAME":"pull_request_target"},
            {"GITHUB_REPOSITORY":"BackstageTalks/other"},
            {"DATA_REPO":"other/Fictional-Data"},
            {"DATA_REPO":s.CODE_REPO},
            {"SPORT_DATA_TOKEN":""},
        ):
            with patch.dict(os.environ, extra):
                with self.assertRaises(ValueError):
                    s.credentials()

    def test_public_repo_is_rejected(self):
        with patch.object(s,"api",return_value={"private":False,"full_name":"BackstageTalks/Fictional-Data"}):
            with self.assertRaises(ValueError):
                s.verify_private("BackstageTalks/Fictional-Data","synthetic-not-a-token")

    def test_missing_and_invalid_budget_never_accept(self):
        with self.assertRaises(ValueError):
            s.validate_state()
        self.fake_state()
        s.validate_state()
        for bad in ({"day":"2030-01-01","calls":-1},{"day":"bad","calls":0},
                    {"day":"2030-01-01","calls":True}):
            (self.state/"usage.json").write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                s.validate_state()

    def fake_state(self):
        for name in s.REQUIRED:
            (self.state/name).write_text("{}")
        (self.state/"usage.json").write_text('{"day":"2030-01-01","calls":3}')
        (self.state/"ledger.json").write_text('{"picks":[],"forecasts":[]}')

    def test_display_same_ref_and_hash(self):
        self.state.rmdir()
        blob=b'{"invented":true}'
        sha=hashlib.sha1(f"blob {len(blob)}\0".encode()+blob).hexdigest()
        revision="a"*40
        paths=[]
        def api(path,token):
            paths.append(path)
            if path.endswith("git/ref/heads/hbt-state"):
                return {"object":{"sha":revision}}
            return {"type":"file","encoding":"base64","content":base64.b64encode(blob).decode(),"sha":sha}
        with patch.object(s,"api",side_effect=api):
            s.pull_display("BackstageTalks/Fictional-Data","synthetic-not-a-token")
        self.assertEqual({p.name for p in self.state.iterdir()},{"ledger.json","teams.json"})
        self.assertTrue(all(p.endswith("?ref="+revision) for p in paths[1:]))

    def test_reservation_commit_only_usage_and_push_nonforce(self):
        """Actual git commit and push to an invented local bare repo; no network."""
        self.fake_state()
        remote=self.root/"remote.git"
        subprocess.run(["git","init","--bare","-q",str(remote)], check=True)
        s.git(self.state,"init","-q","-b",s.BRANCH)
        s.git(self.state,"config","user.name","Fixture")
        s.git(self.state,"config","user.email","")
        s.git(self.state,"add","-A")
        s.git(self.state,"commit","-qm","initial")
        s.git(self.state,"remote","add","origin",str(remote))
        s.git(self.state,"push","-q","origin","HEAD:refs/heads/"+s.BRANCH)
        base=s.git(self.state,"rev-parse","HEAD").decode().strip()
        (self.state/"usage.json").write_text('{"day":"2030-01-01","calls":42}')
        (self.state/"quotes.json").write_text('{"new":"synthetic"}')
        real=s.git
        pushes=[]
        def local(path,*args,authenticated=False):
            if args[:2]==("remote","get-url"):
                return b"https://github.com/BackstageTalks/Fictional-Data.git"
            if authenticated:
                self.assertEqual(args[0],"push")
                self.assertNotIn("--force",args)
                pushes.append(args)
            return real(path,*args)
        with patch.object(s,"git",side_effect=local):
            s.commit_and_push("reserve")
        self.assertEqual(len(pushes),1)
        self.assertEqual(real(self.state,"diff","--name-only",base+"..HEAD").decode().splitlines(),["usage.json"])
        self.assertEqual(real(self.state,"show","HEAD:quotes.json"),b"{}")
        self.assertEqual(real(self.state,"log","-1","--format=%ae").decode().strip(),"")
        self.assertEqual(real(remote,"show",s.BRANCH+":usage.json"),b'{"day":"2030-01-01","calls":42}')

    def test_results_only_commit_excludes_usage_quotes_fixtures_and_feed(self):
        self.fake_state()
        remote=self.root/"remote.git"
        subprocess.run(["git","init","--bare","-q",str(remote)], check=True)
        s.git(self.state,"init","-q","-b",s.BRANCH)
        s.git(self.state,"config","user.name","Fixture")
        s.git(self.state,"config","user.email","")
        s.git(self.state,"add","-A")
        s.git(self.state,"commit","-qm","initial")
        s.git(self.state,"remote","add","origin",str(remote))
        s.git(self.state,"push","-q","origin","HEAD:refs/heads/"+s.BRANCH)
        base=s.git(self.state,"rev-parse","HEAD").decode().strip()
        (self.state/"ledger.json").write_text('{"picks":[],"forecasts":[{"result":"home"}]}')
        (self.state/"scores.csv").write_text("synthetic final")
        (self.state/"settlement-report.json").write_text('{"new":1}')
        for name in ("quotes.json","fixtures.json"):
            (self.state/name).write_text('{"should_not_push":true}')
        (self.state/"usage.json").write_text('{"day":"2030-01-01","calls":42}')
        (self.state/"feed").mkdir(); (self.state/"feed/data.csv").write_text("invented")
        real=s.git
        def local(path,*args,authenticated=False):
            if args[:2]==("remote","get-url"):
                return b"https://github.com/BackstageTalks/Fictional-Data.git"
            if authenticated:
                self.assertEqual(args[0],"push")
                self.assertNotIn("--force",args)
            return real(path,*args)
        with patch.object(s,"git",side_effect=local):
            s.commit_and_push("settle")
            real(self.state,"add","quotes.json")
            with self.assertRaises(ValueError):
                s.commit_and_push("settle")
        self.assertEqual(set(real(self.state,"diff","--name-only",base+"..HEAD").decode().splitlines()),
                         {"ledger.json","scores.csv","settlement-report.json"})
        real(self.state,"reset","-q")
        with patch.object(s,"git",side_effect=local):
            s.commit_and_push("evening")        # the evening results may store the feed too, still no prices or counters
        self.assertEqual(set(real(self.state,"diff","--name-only",base+"..HEAD").decode().splitlines()),
                         {"ledger.json","scores.csv","settlement-report.json","feed/data.csv"})
        self.assertEqual(real(remote,"show",s.BRANCH+":usage.json"),b'{"day":"2030-01-01","calls":3}')
        self.assertEqual(real(remote,"show",s.BRANCH+":quotes.json"), b"{}")

    def test_literal_extraction_does_not_execute_source(self):
        fixture=json.loads(Path("fixtures/synthetic-config.json").read_text())
        model="DRAW_FACTOR = 1.4\nclass Config:\n"+"\n".join(f"    {k} = {v!r}" for k,v in fixture["model"].items())
        offer="\n".join(f"{k.upper()} = {v!r}" for k,v in fixture["offer"].items())
        nation='LEAGUE = "wc-men"\nHOST = f"{LEAGUE}:123"\nclass Config:\n'+"\n".join(f"    {k} = {v!r}" for k,v in fixture["nations"].items())
        update='def fetch_french(year):\n    return {"key":"invented"}'
        unsupported='\nraise RuntimeError("never execute")\n'
        got=s.runtime_config(model+unsupported,offer+unsupported,nation+unsupported,update+unsupported)
        self.assertEqual(got["model"],fixture["model"])
        self.assertEqual(got["nation_host"],"wc-men:123")
        self.assertEqual(got["french_form_key"],"invented")


if __name__=="__main__":
    unittest.main()
