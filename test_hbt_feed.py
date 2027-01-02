from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import hbt_feed as f

NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


def match(i):
    return {"id": i, "league": {"id": 0, "season": 2026}, "date": "2026-12-19T18:00:00.000Z", "homeTeam": {"id": 1, "name": "A"}, "awayTeam": {"id": 2, "name": "B"},
            "state": {"score": {"current": "30 - 28", "firstHalf": "15 - 14", "secondHalf": None}, "description": "Finished"}}


class Fake:
    def __init__(self, left=90, fail=None):
        self.left, self.fail, self.urls = left, fail, []

    def open(self, request, timeout):
        url = urlparse(request.full_url)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.urls.append((url.path, q))
        if self.fail:
            raise HTTPError(request.full_url, self.fail, "secret", {}, None)
        self.left -= 1
        rows = [{"id": n, "name": name, "country": {"name": c}} for n, (c, name, _) in enumerate(f.LEAGUES)] if url.path == "/leagues" else \
            [dict(match(5), state={"score": {"current": "33 - 30"}, "description": "Finished"})] if "date" in q else \
            [match(int(q["leagueId"]) * 1000 + i) for i in range(int(q["offset"]), min(150, int(q["offset"]) + 100))]
        answer = io.BytesIO(json.dumps({"data": rows, "pagination": {"totalCount": 150 if "leagueId" in q else len(rows)}}).encode())
        answer.headers = {"x-ratelimit-requests-remaining": str(self.left)}
        return answer


class Feed(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / "feed"

    def run_feed(self, fake, calls=7, now=NOW):
        return f.run(self.root, "secret", now, calls, opener=fake, pause=lambda s: None)

    def test_resumes_and_never_asks_a_stored_season_again(self):
        first = self.run_feed(Fake())
        self.assertEqual((first["requests"], first["seasons"], first["problem"]), (7, 2, None))
        rows = list(f.read(self.root / "de-2hbl-2026.csv").values())
        self.assertEqual((len(rows), rows[0]["score"], rows[0]["first"], rows[0]["second"]), (150, "30-28", "15-14", ""))
        fake = Fake()
        self.run_feed(fake)
        self.assertEqual([u[1].get("date") for u in fake.urls[:2]], ["2026-12-23", "2026-12-22"])
        self.assertEqual(fake.urls[2][1]["leagueId"], "2")
        self.assertEqual(f.read(self.root / "de-2hbl-2026.csv")["5"]["score"], "33-30")      # the daily list corrects one match
        fake = Fake()
        self.run_feed(fake, now=NOW + timedelta(days=8))
        self.assertEqual(fake.urls[2][1]["leagueId"], "0")     # the running season is read again after a week

    def test_evening_reads_one_day_and_no_history(self):
        self.run_feed(Fake())
        fake = Fake()
        report = f.run(self.root, "secret", NOW + timedelta(days=8), 4, opener=fake, pause=lambda s: None, days=[NOW.date()])
        self.assertEqual(([u[1].get("date") for u in fake.urls], report["requests"], report["problem"]), (["2026-12-23"], 1, None))
        self.assertEqual(f.read(self.root / "de-2hbl-2026.csv")["5"]["score"], "33-30")

    def test_evening_goes_on_where_the_last_run_ended(self):
        self.run_feed(Fake())
        class Long(Fake):       # 450 matches of the day, ours is on the first page
            def open(self, request, timeout):
                answer = super().open(request, timeout)
                rows = json.loads(answer.read())["data"] if self.urls[-1][1]["offset"] == "0" else [dict(match(9), league={"id": 9999})]
                answer = io.BytesIO(json.dumps({"data": rows, "pagination": {"totalCount": 450}}).encode())
                answer.headers = {"x-ratelimit-requests-remaining": "80"}
                return answer
        offsets = []
        for _ in range(3):
            fake = Long()
            self.assertIsNone(f.run(self.root, "secret", NOW, 4, opener=fake, pause=lambda s: None, days=[NOW.date()])["problem"])
            self.assertEqual(f.read(self.root / "de-2hbl-2026.csv")["5"]["score"], "33-30")
            offsets.append([u[1]["offset"] for u in fake.urls])
        self.assertEqual(offsets, [["0", "100", "200", "300"], ["400"], ["0", "100", "200", "300"]])
        both, asked = [NOW.date() - timedelta(days=1), NOW.date()], set()
        for _ in range(6):
            fake = Long()
            f.run(self.root, "secret", NOW, 4, opener=fake, pause=lambda s: None, days=both)
            asked |= {(u[1]["date"], u[1]["offset"]) for u in fake.urls}
        self.assertEqual(len(asked), 10)        # after midnight every page of both days gets its turn
        self.assertIn("were not read", f.run(self.root, "secret", NOW, 0, opener=Fake(), pause=lambda s: None)["problem"])    # the daily run still says it

    def test_stops_near_the_daily_limit_and_hides_the_key(self):
        self.assertEqual(self.run_feed(Fake(left=7), calls=50)["requests"], 2)
        report = self.run_feed(Fake(fail=403), calls=50)
        self.assertEqual((report["requests"], report["problem"]), (1, "feed: HTTP 403 at /matches"))
        self.assertNotIn("secret", str(report))

    def test_history_leaves_requests_for_the_later_runs_of_the_day(self):
        self.run_feed(Fake())
        fake = Fake(left=f.DAY_RESERVE + 4)
        report = self.run_feed(fake, calls=60)
        self.assertEqual((fake.left, report["problem"]), (f.DAY_RESERVE, None))
        fake = Fake(left=f.DAY_RESERVE - 1)
        self.run_feed(fake, calls=60)
        self.assertEqual([set(u[1]) & {"date", "leagueId"} for u in fake.urls], [{"date"}, {"date"}])

    def test_unread_matches_of_the_day_are_a_problem(self):
        self.assertIn("429", self.run_feed(Fake(fail=429))["problem"])
        self.assertIn("near", self.run_feed(Fake(left=6))["problem"])

    def test_missing_or_malformed_quota_header_stops_after_first_request(self):
        for header in (None, "not-a-number"):
            with self.subTest(header=header):
                self.root = self.root.with_name("feed-missing" if header is None else "feed-malformed")
                fake, real = Fake(), Fake.open
                def cut(request, timeout):
                    answer = real(fake, request, timeout)
                    if header is None:
                        answer.headers.pop("x-ratelimit-requests-remaining")
                    else:
                        answer.headers["x-ratelimit-requests-remaining"] = header
                    return answer
                fake.open = cut
                report = self.run_feed(fake, calls=60)
                self.assertEqual((len(fake.urls), report["requests"]), (1, 1))
                self.assertIn("matches of the day were not read", report["problem"])
                self.assertIn("quota header unavailable", report["problem"])
                self.assertEqual(report["seasons"], 0)

    def test_missing_quota_on_incomplete_daily_page_never_commits_partial_rows(self):
        self.run_feed(Fake())
        before = (self.root / "de-2hbl-2026.csv").read_bytes()
        fake, real = Fake(), Fake.open
        def cut(request, timeout):
            answer = real(fake, request, timeout)
            if "date" in fake.urls[-1][1]:
                body = json.loads(answer.read())
                body["pagination"]["totalCount"] = 101
                answer = io.BytesIO(json.dumps(body).encode())
                answer.headers = {}
            return answer
        fake.open = cut
        report = self.run_feed(fake, calls=60)
        self.assertEqual((len(fake.urls), report["requests"]), (1, 1))
        self.assertIn("matches of the day were not read", report["problem"])
        self.assertIn("quota header unavailable", report["problem"])
        self.assertEqual((self.root / "de-2hbl-2026.csv").read_bytes(), before)

    def test_missing_quota_after_complete_daily_lists_stops_optional_history(self):
        self.run_feed(Fake())
        fake, real = Fake(), Fake.open
        def cut(request, timeout):
            answer = real(fake, request, timeout)
            if len(fake.urls) == 2:
                answer.headers.pop("x-ratelimit-requests-remaining")
            return answer
        fake.open = cut
        report = self.run_feed(fake, calls=60)
        self.assertEqual((len(fake.urls), report["requests"]), (2, 2))
        self.assertIsNone(report["problem"])
        self.assertTrue(any("quota header unavailable" in item for item in report["report"]))

    def test_an_empty_page_before_the_end_is_not_complete(self):
        fake, real = Fake(), Fake.open
        def cut(request, timeout):
            answer = real(fake, request, timeout)
            if "offset=100" in request.full_url:
                headers, answer = answer.headers, io.BytesIO(json.dumps({"data": [], "pagination": {"totalCount": 150}}).encode())
                answer.headers = headers
            return answer
        fake.open = cut
        report = self.run_feed(fake)
        self.assertEqual((report["seasons"], "empty page" in report["problem"]), (0, True))

    def test_a_list_without_its_length_is_not_complete(self):
        fake, real = Fake(), Fake.open
        def cut(request, timeout):
            answer = real(fake, request, timeout)
            body = json.loads(answer.read())
            headers, answer = answer.headers, io.BytesIO(json.dumps({"data": body["data"]}).encode())
            answer.headers = headers
            return answer
        fake.open = cut
        self.assertIn("totalCount", self.run_feed(fake)["problem"])


class Load(unittest.TestCase):
    def test_results_fixtures_and_called_off(self):
        base = dict(first="", second="", week="3")
        rows = {str(i): dict(base, id=str(i), start_utc=f"2026-{9 + i // 28 % 3:02}-{i % 28 + 1:02}T{i % 5 + 15}:00:00.000Z", home_id=str(i % 9), home=f"T{i % 9} ",
                             away_id=str(10 + i % 7), away=f"T{10 + i % 7}", status="Finished", score="30-28") for i in range(130)}
        extra = dict(base, home_id="1", home="T1", away_id="12", away="T12", score="")
        rows |= {"900": dict(extra, id="900", start_utc="2026-12-26T15:00:00.000Z", status="Not started"),
                 "901": dict(extra, id="901", start_utc="2026-12-27T15:00:00.000Z", status="Not started", week="Final"),
                 "902": dict(extra, id="902", start_utc="2026-12-20T15:00:00.000Z", status="Cancelled")}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            f.store(root / "no-eliteserien-2026.csv", rows)
            f.store(root / "de-hbl-2026.csv", rows)              # official elsewhere
            f.store(root / "pl-superliga-2026.csv", {"1": rows["1"]})      # too little history
            results, fixtures, teams, off = f.load(root, NOW)
        self.assertEqual({r["league"] for r in results}, {"no-eliteserien"})
        self.assertEqual([(x["event_id"], x["phase"]) for x in fixtures], [("hh:900", "regular"), ("hh:901", "playoff")])
        self.assertEqual((off, teams["no-eliteserien:1"]), ({"hh:902"}, {"name": "T1", "aliases": ["T1"]}))

    def test_proved_correction_until_the_provider_changes_the_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            line = dict(zip(f.FIELDS, ("7", "2026-12-01T18:00:00Z", "1", "A", "2", "B", "Finished", "56-60", "22-22", "34-38", "")))
            fix = {"7": {"league": "de-2hbl", "start_utc": line["start_utc"], "was": "56-60", "score": "35-41", "proof": ["x"]}}
            (folder / "corrections.json").write_text(json.dumps(fix))
            def goals(**change):
                f.store(folder / "de-2hbl-2026.csv", {"7": dict(line, **change)})
                found = []
                f.load(folder, NOW, found)
                return [(r["home_goals"], r["away_goals"]) for r in found]
            self.assertEqual(goals(), [(35, 41)])
            self.assertEqual(f.read(folder / "de-2hbl-2026.csv")["7"]["score"], "56-60")      # the file stays as received
            self.assertEqual(goals(score="34-41"), [(34, 41)])
            self.assertEqual(goals(start_utc="2026-12-02T18:00:00Z"), [(56, 60)])
            self.assertEqual(goals(status="Finished after extra time", first="28-28", second="28-28"), [(56, 56)])

    def test_history_needs_120_played_matches(self):
        r = dict(first="", second="", week="3", home_id="1", home="A", away_id="2", away="B", status="Finished", score="30-28")
        rows = {str(i): dict(r, id=str(i), start_utc=f"2026-{10 + i // 28 % 2}-{i % 28 + 1:02}T{10 + i // 56}:00:00.000Z") for i in range(120)}
        def size(more):
            with tempfile.TemporaryDirectory() as folder:
                f.store(Path(folder) / "no-eliteserien-2026.csv", {**rows, **more})
                return len(f.load(Path(folder), NOW)[0])
        self.assertEqual(size({}), 120)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "no-eliteserien-2026.csv"
            rows2 = dict(rows, duplicate=dict(rows["1"], id="121"))
            f.store(path, rows2)
            settlement = []
            self.assertEqual(len(f.load(path.parent, NOW, settlement)[0]), 120)
            self.assertEqual(len(settlement), 121)
            rows2["0"]["status"] = "Awarded"
            rows2["future"] = dict(r, id="122", status="Not started", score="", start_utc="2027-01-02T18:00:00Z")
            f.store(path, rows2)
            settlement = []
            results, fixtures, teams, off = f.load(path.parent, NOW, settlement)
            self.assertEqual((results, fixtures, off), ([], [], {"hh:0"}))
            self.assertIn("no-eliteserien:1", teams)
            self.assertIn("hh:121", {x["event_id"] for x in settlement})
        self.assertEqual(size({"0": dict(rows["0"], start_utc="2027-01-02T18:00:00.000Z")}), 0)
        self.assertEqual(size({"0": dict(rows["1"], id="0", start_utc=rows["1"]["start_utc"].replace("Z", "+00:00"))}), 0)

    def test_the_same_match_counts_once_for_the_history(self):
        r = dict(first="", second="", week="3", start_utc="2026-10-02T18:00:00.000Z", home_id="1", home="A", away_id="2", away="B", status="Finished", score="30-28")
        with tempfile.TemporaryDirectory() as folder:
            f.store(Path(folder) / "no-eliteserien-2026.csv", {str(i): dict(r, id=str(i)) for i in range(130)})
            self.assertEqual(f.load(Path(folder), NOW)[0], [])

    def test_only_sixty_minutes_count(self):
        r = dict(status="Finished after extra time", score="35-34", first="14-15", second="15-14")
        self.assertEqual(f.regulation(r), (29, 29))
        self.assertIsNone(f.regulation(dict(r, second="")))
        self.assertEqual(f.regulation(dict(r, status="Finished")), (35, 34))        # the halves came late
        self.assertIsNone(f.regulation(dict(r, status="Finished", score="10-0", first="", second="")))
        self.assertIsNone(f.regulation(dict(r, status="Not started")))


if __name__ == "__main__":
    unittest.main()
