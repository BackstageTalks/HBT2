"""Synthetic offline tests; no live identities, API keys or provider traffic."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.message import Message
import gzip
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import hbt_pulse_research as p

NOW = datetime(2099, 8, 15, 12, 0, tzinfo=timezone.utc)
DAY = p.day_of(NOW)


def event(eid="synthetic-1"):
    return {"sport": "handball", "eventId": eid, "country": "Inventedland", "league": "Invented League",
            "home": "Imaginary A", "away": "Imaginary B", "startTime": p.iso(NOW - timedelta(days=1)),
            "updatedAt": p.iso(NOW - timedelta(hours=22)), "score": {"home": "28", "away": 25},
            "periodScores": {"home": [14, 14], "away": [12, 13], "labels": ["1H", "2H"]},
            "settlement": {"final": True, "inPlay": False, "state": "final"}}


def body(page=1, total=1, rows=None):
    n = min(p.LIMIT, max(0, total - (page - 1) * p.LIMIT))
    return {"page": page, "limit": p.LIMIT, "total": total, "totalPages": (total + p.LIMIT - 1) // p.LIMIT,
            "hasNextPage": page * p.LIMIT < total, "hasPrevPage": page > 1,
            "results": rows if rows is not None else [event(f"synthetic-{page}-{i}") for i in range(n)]}


def headers(limit="1", remaining="0", reset="1", encoding=None):
    h = Message()
    for name, value in (("X-RateLimit-Limit", limit), ("X-RateLimit-Remaining", remaining), ("X-RateLimit-Reset", reset), ("Content-Encoding", encoding)):
        if value is not None:
            h[name] = value
    return h


class FakeResponse:
    def __init__(self, path, value, h=None, status=200, raw=None):
        self.path, self.status = path, status
        self.headers = h or headers()
        self.stream = io.BytesIO(p.json_bytes(value) if raw is None else raw)
    def geturl(self): return self.path
    def read(self, n): return self.stream.read(n)
    def __enter__(self): return self
    def __exit__(self, *args): pass


class MemoryArchive:
    def __init__(self, fail_reserve=False, fail_save=False):
        self.log = []
        self.fail_reserve = fail_reserve
        self.fail_save = fail_save
    def preflight(self, day, pages): self.log.append(("preflight", day, pages))
    def reserve(self, day, book, page, run, attempt, now):
        self.log.append(("reserve", book, page))
        if self.fail_reserve: raise p.Stop("synthetic reserve failure")
    def save(self, day, book, page, data):
        self.log.append(("save", book, page, data))
        if self.fail_save: raise p.Stop("synthetic save failure")


class FakeOpener:
    def __init__(self, archive, values=None):
        self.archive = archive
        self.values = list(values or [])
        self.calls = []
    def open(self, request, timeout):
        step = next(((book, page) for book in p.BOOKS for page in range(1, p.MAX_PAGES + 1)
                     if p.url(book, page) == request.full_url), None)
        assert step is not None and self.archive.log[-1] == ("reserve", *step)
        self.calls.append(step)
        self.archive.log.append(("request", *step))
        assert request.get_method() == "GET" and request.get_header("X-secret") == "fake-test-token"
        value = self.values.pop(0) if self.values else body()
        if isinstance(value, Exception): raise value
        if callable(value): return value(request.full_url)
        return FakeResponse(request.full_url, value)


def execute(archive, opener, pages=1, stats=None):
    return p.run(archive, "fake-test-token", pages, "111", "1", stats, opener=opener, clock=lambda: NOW, pause=lambda _: None)


class ResearchTests(unittest.TestCase):
    def test_scoped_urls(self):
        self.assertIn("sport=handball&limit=30&page=1&final=true", p.url("tipsport", 1))
        self.assertIn("final=true", p.url("doxxbet-sk", 1))
        self.assertNotIn("final=true", p.url("winamax", 1))
        for book,page in (("other",1),("tipsport",4),("tipsport",True)):
            with self.assertRaises(p.Stop): p.url(book,page)

    def test_header_valid(self):
        self.assertEqual(p.rate_headers(headers()), {"limit":1,"remaining_in_window":0,"window_seconds":1})

    def test_header_missing_and_wrong(self):
        for h in (headers(limit=None),headers(remaining=None),headers(reset=None),headers(reset="60"),
                  headers(remaining="2"),headers(reset="1.0"),headers(limit="3"),headers(remaining="-1")):
            with self.assertRaises(p.Stop): p.rate_headers(h)

    def test_header_duplicate(self):
        h=headers();h["X-RateLimit-Limit"]="1"
        with self.assertRaises(p.Stop): p.rate_headers(h)

    def test_duplicate_json_keys(self):
        with self.assertRaises(p.Stop): p.read_json(b'{"sport":"handball","sport":"tennis"}')
        with self.assertRaises(p.Stop): p.read_json(b'{"value":NaN}')

    def test_page_empty(self):
        self.assertEqual(p.page_envelope(body(total=0),1),([],0,False,set()))
        b=body(total=0);b["totalPages"]=1
        self.assertEqual(p.page_envelope(b,1),([],0,False,set()))

    def test_page_strict_metadata(self):
        for k,v in (("page",2),("page",True),("limit",25),("totalPages",99),("hasNextPage",True),("hasPrevPage",True),
                    ("total",True),("results",{})):
            b=body();b[k]=v
            with self.assertRaises(p.Stop):p.page_envelope(b,1)
        with self.assertRaises(p.Stop):p.page_envelope(body(),1,2)

    def test_sport_mixing_blocks_page(self):
        b=body();b["results"][0]["sport"]="table_tennis"
        with self.assertRaises(p.Stop):p.page_envelope(b,1)

    def test_duplicate_or_invalid_events_block(self):
        b=body(total=2,rows=[event(),event()])
        with self.assertRaises(p.Stop):p.page_envelope(b,1)
        with self.assertRaises(p.Stop):p.page_envelope(body(rows=[event("../../bad")]),1)

    def test_final_two_halves(self):
        r=p.normalize("tipsport",event(),NOW)
        self.assertEqual(r["halves"],{"home_h1":14,"home_h2":14,"away_h1":12,"away_h2":13})
        self.assertIsNone(r["canonical_event_id"])
        self.assertEqual(r["quality"],"provider_final_two_halves_unlinked")

    def test_halves_missing_or_conflicted_held(self):
        for periods in (None,{"home":[14,13],"away":[12,13]}, {"home":[14,14,0],"away":[12,13,0]},
                        {"home":[14,14],"away":[12,13],"labels":["2H","1H"]},
                        {"home":[14,14],"away":[12,13],"scheduled":4}, {"home":[True,27],"away":[12,13]}):
            r=event();r["periodScores"]=periods
            got=p.normalize("doxxbet-sk",r,NOW)
            self.assertIsNone(got["halves"])
            self.assertEqual(got["quality"],"provider_final_halves_held_unlinked")

    def test_unlabeled_documented_arrays(self):
        r=event();del r["periodScores"]["labels"]
        self.assertIsNotNone(p.normalize("doxxbet-sk",r,NOW)["halves"])

    def test_not_final_and_admin_rejected(self):
        for state in ({"final":False,"inPlay":False},{"final":True,"inPlay":True},
                      {"final":True,"inPlay":False,"state":"abandoned"}, {"final":True,"inPlay":False,"delisted":True},
                      {"final":True,"inPlay":False,"reason":"forfeit"}, {"final":1,"inPlay":False}):
            r=event();r["settlement"]=state
            self.assertIsNone(p.normalize("tipsport",r,NOW))
        r=event();r["moreInfo"]={"resultPart":"retired1"};self.assertIsNone(p.normalize("doxxbet-sk",r,NOW))

    def test_administrative_ended_how_and_status_fields(self):
        for section,key,value in (("settlement","endedHow","retired"),("settlement","endedHow","forfeit"),("settlement","endedBy","walkover"),("moreInfo","resultPart","forfait"),
                                  ("moreInfo","eventState","cancelled"),("moreInfo","endUnproven",True),("matchClock","statusName","administrative"),("", "status", {"type":"retired"}),("", "forfeit",True)):
            row=event();target=row.setdefault(section,{}) if section else row;target[key]=value
            self.assertIsNone(p.normalize("tipsport",row,NOW),(section,key,value))
        row=event();row["moreInfo"]={"resultPart":"notstarted"}  # documented graded DOXXbet non-live fixture; not a retirement
        self.assertIsNotNone(p.normalize("doxxbet-sk",row,NOW))

    def test_datetime_window_and_unusable_ids(self):
        for when in (NOW-timedelta(days=31), NOW+timedelta(days=1), NOW-timedelta(minutes=2)):
            r=event();r["startTime"]=p.iso(when)
            self.assertIsNone(p.normalize("winamax",r,NOW))
        r=event();r["startTime"]="2099-08-14T12:00:00";self.assertIsNone(p.normalize("winamax",r,NOW))
        r=event();r["home"]=r["away"];self.assertIsNone(p.normalize("winamax",r,NOW))
        r=event();r["score"]["away"]=False;self.assertIsNone(p.normalize("winamax",r,NOW))

    def test_proof_gate_exact(self):
        env={"GITHUB_REPOSITORY":p.CODE_REPO,"DATA_REPO":p.REPO,"GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"workflow_dispatch",
             "HBT_PULSE_RESEARCH":"on","SPORT_SPLIT_ENABLED":"on","PRO_CONFIRMED":"true","PAGES_PER_BOOK":"1","GITHUB_RUN_ID":"123","GITHUB_RUN_ATTEMPT":"1"}
        self.assertEqual(p.config(env),(1,"123","1"))
        for key,bad in (("GITHUB_REPOSITORY","Other/HBT2"),("DATA_REPO","BackstageTalks/TTBT"),("GITHUB_REF","refs/heads/dev"),
                        ("GITHUB_EVENT_NAME","pull_request"),("HBT_PULSE_RESEARCH","off"),("SPORT_SPLIT_ENABLED","off"),
                        ("PRO_CONFIRMED","false"),("PAGES_PER_BOOK","4"),("GITHUB_RUN_ID","../bad")):
            altered=dict(env);altered[key]=bad
            with self.assertRaises(p.Stop):p.config(altered)

    def test_three_books_one_page_and_receipt_before_call(self):
        a=MemoryArchive();o=FakeOpener(a);s=execute(a,o)
        self.assertEqual(o.calls,[(b,1) for b in p.BOOKS])
        self.assertEqual((s.attempts,s.pages,s.finals,s.halves),(3,3,3,3))
        for item in a.log:
            if item[0]=="save": self.assertEqual(item[3]["rows"][0]["sport"],"handball")

    def test_receipt_failure_makes_zero_calls(self):
        a=MemoryArchive(fail_reserve=True);o=FakeOpener(a)
        with self.assertRaises(p.Stop):execute(a,o)
        self.assertFalse(o.calls)

    def test_429_stops_all_books_no_retry(self):
        a=MemoryArchive();o=FakeOpener(a,[HTTPError(p.url("tipsport",1),429,"rate",{},None)])
        with self.assertRaises(HTTPError):execute(a,o)
        self.assertEqual(len(o.calls),1);self.assertEqual(a.log[-1][0],"request")

    def test_missing_header_stops_all(self):
        a=MemoryArchive();o=FakeOpener(a,[lambda u:FakeResponse(u,body(),headers(reset=None))])
        with self.assertRaises(p.Stop):execute(a,o)
        self.assertEqual(len(o.calls),1)

    def test_redirect_mismatch_stops(self):
        a=MemoryArchive();o=FakeOpener(a,[lambda _:FakeResponse("https://example.invalid/",body())])
        with self.assertRaises(p.Stop):execute(a,o)
        self.assertEqual(len(o.calls),1)

    def test_gzip_and_hash(self):
        a=MemoryArchive();b=body();raw=p.json_bytes(b);o=FakeOpener(a,[lambda u:FakeResponse(u,b,headers(encoding="gzip"),raw=gzip.compress(raw))])
        self.assertEqual(execute(a,o).pages,3)
        import hashlib
        saved=next(item[3] for item in a.log if item[0]=="save")
        self.assertEqual(saved["source_sha256"],hashlib.sha256(raw).hexdigest())

    def test_save_failure_never_continues(self):
        a=MemoryArchive(fail_save=True);o=FakeOpener(a)
        with self.assertRaises(p.Stop):execute(a,o)
        self.assertEqual(len(o.calls),1)

    def test_nine_max_pages_and_round_robin(self):
        a=MemoryArchive();o=FakeOpener(a,[body(page=i,total=1000) for i in (1,1,1,2,2,2,3,3,3)])
        s=execute(a,o,3)
        self.assertEqual(o.calls,[(b,i) for i in (1,2,3) for b in p.BOOKS])
        self.assertEqual((s.pages,s.attempts,s.finals,s.halves),(9,9,270,270))

    def test_repeated_page_stops_all(self):
        a=MemoryArchive();one=body(total=60);two=body(page=2,total=60,rows=deepcopy(one["results"]))
        o=FakeOpener(a,[one,one,one,two]);s=p.Stats()
        with self.assertRaises(p.Stop):execute(a,o,2,s)
        self.assertEqual((len(o.calls),s.pages),(4,3))

    def test_no_useful_final_ends_book(self):
        a=MemoryArchive();x=body(total=60)
        for r in x["results"]:r["settlement"]["final"]=False
        o=FakeOpener(a,[x,body(),body()]);s=execute(a,o,3)
        self.assertEqual((s.pages,s.finals),(3,2))
        self.assertEqual(len(o.calls),3)


class LocalGitArchiveTests(unittest.TestCase):
    """Use local git remote only; exercise persistence and compare-and-swap."""
    def make(self, tmp):
        root=Path(tmp); remote=root/"remote.git"; work=root/"state"
        def git(path,*args,authenticated=False):
            return subprocess.run(["git","-C",str(path),*args],check=True,capture_output=True).stdout
        git(root,"init","--bare","-q",str(remote));git(root,"init","-q","-b",p.BRANCH,str(work))
        git(work,"remote","add","origin",str(remote));git(work,"config","user.name","Synthetic Test");git(work,"config","user.email","synthetic@example.invalid")
        (work/"usage.json").write_text('{"day":"2099-08-15","calls":0}\n')
        (work/"ledger.json").write_text('[]\n')
        git(work,"add","usage.json","ledger.json");git(work,"commit","-qm","synthetic base");git(work,"push","-q","origin",p.BRANCH)
        a=p.PrivateArchive.__new__(p.PrivateArchive);a.path=work;a.remote=str(remote);a.ordinary_usage={"day":DAY,"calls":0}
        return a,git,remote

    def test_private_receipt_and_page_nonoverwrite(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d);base=git(a.path,"show","HEAD:ledger.json")
            with patch.object(p.sport_state,"git",git):
                a.reserve(DAY,"tipsport",1,"12","1",NOW)
                self.assertEqual(a.head(),a.remote_sha())
                a.save(DAY,"tipsport",1,{"sport":"handball","rows":[]})
                self.assertEqual(a.head(),a.remote_sha())
                self.assertEqual(git(a.path,"show","HEAD:ledger.json"),base)
                self.assertEqual(git(a.path,"show","HEAD:usage.json"),b'{"day":"2099-08-15","calls":0}\n')
                self.assertIn(b"handball",gzip.decompress(git(a.path,"show",f"HEAD:research/pulse-handball/days/{DAY}/tipsport/page-1.json.gz")))
                with self.assertRaises(p.Stop):a.reserve(DAY,"tipsport",1,"13","1",NOW)
                with self.assertRaises(p.Stop):a.save(DAY,"tipsport",1,{"different":True})

    def test_crash_after_receipt_still_counts_for_ordinary(self):
        from hbt_pulse_budget import research_reserved, room
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d)
            with patch.object(p.sport_state,"git",git):a.reserve(DAY,"tipsport",1,"12","1",NOW)
            # Simulate hard crash before saving any provider response. A fresh
            # clone independently sees the committed receipt, not a local count.
            later=Path(d)/"later";git(Path(d),"clone","-q","-b",p.BRANCH,str(remote),str(later))
            self.assertEqual(research_reserved(later,DAY),1)
            self.assertFalse(room(121,1,39))
            self.assertFalse((later/p.ROOT/"days"/DAY).exists())

    def test_research_preflight_preserves_same_key_ordinary_headroom(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d);day=p.day_of(datetime.now(timezone.utc))
            with patch.object(p.sport_state,"git",git):
                a.ordinary_usage={"day":day,"calls":112};a.preflight(day,3)
                a.ordinary_usage={"day":day,"calls":113}
                with self.assertRaises(p.Stop):a.preflight(day,3)
                a.ordinary_usage={"day":"2999-01-01","calls":0}
                with self.assertRaises(p.Stop):a.preflight(day,1)

    def test_remote_changed_blocks_followup_before_write(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d)
            other=Path(d)/"other";git(Path(d),"clone","-q","-b",p.BRANCH,str(remote),str(other))
            git(other,"config","user.name","Synthetic");git(other,"config","user.email","fake@example.invalid")
            (other/"other.txt").write_text("synthetic\n");git(other,"add","other.txt");git(other,"commit","-qm","other");git(other,"push","-q","origin",p.BRANCH)
            with patch.object(p.sport_state,"git",git):
                with self.assertRaises(p.Stop):a.reserve(DAY,"tipsport",1,"12","1",NOW)
            self.assertFalse((a.path/p.ROOT).exists())

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            a,git,remote=self.make(d)
            outside=Path(d)/"outside";outside.mkdir();(a.path/"research").symlink_to(outside,target_is_directory=True)
            with self.assertRaises(p.Stop):a.safe_path(p.ROOT/"receipts"/DAY/"x.json")
            with self.assertRaises(p.Stop):a.safe_path(Path("ledger.json"))


if __name__ == "__main__":
    unittest.main()
