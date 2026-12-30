"""Synthetic offline tests; no provider data."""
from datetime import date
import io
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError

import hbt_details as d

DAY = date(2030, 1, 10)
NOW = 1894500000


def event(i, league=7, country="Germany", kind="finished", start=NOW - 90000):
    side = lambda n: {"id": i * 10 + n, "name": f"T{n}"}
    return {"id": i, "startTimestamp": start, "status": {"type": kind}, "homeTeam": side(1), "awayTeam": side(2), "homeScore": {"current": 31, "normaltime": 28},
            "awayScore": {"current": 30}, "tournament": {"category": {"name": country}, "uniqueTournament": {"id": league, "name": "L"}}}


class Fake:
    def __init__(self, days=(), left=None, fail=None, empty=()):
        self.days, self.left, self.fail, self.empty, self.paths = list(days), left, fail, set(empty), []

    def open(self, request, timeout):
        path = request.full_url.split("/api/handball/")[1]
        self.paths.append(path)
        if self.fail:
            raise HTTPError(request.full_url, self.fail, "secret", {}, io.BytesIO())
        if path.startswith("matches/"):
            data = {"events": self.days.pop(0) if self.days else []}
        elif path.endswith("/statistics"):
            data = {} if int(path.split("/")[1]) in self.empty else {"statistics": [
                {"period": "1ST", "groups": []}, {"period": "ALL", "groups": [{"statisticsItems": [{"name": "Saves", "homeValue": 9, "awayValue": 11}, {"name": "Text"}]}]}]}
        elif path.endswith("/seasons"):
            data = {"seasons": [{"id": 1}, {"id": 2}]}
        else:
            season, page = int(path.split("/")[3]), int(path.split("/")[-1])
            data = {"events": [event(1000 * season + 100 * page + n) for n in range(30)] if page < 2 else []}
        answer = io.BytesIO(json.dumps(data).encode())
        answer.code, answer.headers = 200, {} if self.left is None else {"x-ratelimit-requests-remaining": str(self.left)}
        return answer


class Details(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "x"

    def day(self, fake, day=DAY):
        self.assertTrue(d.claim(self.folder, day))
        problem = d.run(self.folder, day, d.Client("secret", fake, lambda s: None), NOW)
        return problem, json.loads((self.folder / f"{day}.json").read_text())

    def test_new_matches_first_then_old_seasons_within_the_limit(self):
        fake = Fake([[event(1), event(2, country="Japan"), event(3, kind="inprogress"), event(4, start=NOW - 60)], [event(5, start=NOW - 170000)]])
        problem, book = self.day(fake)
        self.assertEqual((problem, book["result"], len(fake.paths), book["calls"]), (None, "ok", d.LIMIT, d.LIMIT))
        self.assertEqual(fake.paths[:6], ["matches/09/01/2030", "matches/08/01/2030", "match/1/statistics", "match/5/statistics", "unique-tournament/7/seasons",
                                          "unique-tournament/7/season/1/matches/last/0"])
        self.assertEqual((book["rows"][0]["stats"], book["rows"][0]["score"]), ({"Saves": [9, 11, None, None]}, [28, 30]))
        self.assertNotIn("secret", json.dumps(book))
        again = Fake()
        self.day(again, date(2030, 1, 11))
        self.assertFalse({p for p in again.paths if p.endswith("statistics")} & set(fake.paths))       # no match is paid twice

    def test_a_claimed_day_is_never_read_again(self):
        self.day(Fake())
        self.assertFalse(d.claim(self.folder, DAY))
        with self.assertRaises(ValueError):
            d.run(self.folder, DAY, d.Client("secret", Fake()), NOW)

    def test_provider_limit_and_refusal_stop_the_run(self):
        fake = Fake([[event(1), event(2)]], left=0)
        self.assertEqual((self.day(fake)[0], len(fake.paths)), (None, 1))
        fake = Fake(fail=403)
        self.assertEqual((self.day(fake, date(2030, 1, 11))[0], len(fake.paths)), ("http-403", 1))

    def test_a_league_without_statistics_is_left(self):
        rows = [event(i) for i in range(1, 9)]
        fake = Fake([rows], empty=range(1, 100000))
        book = self.day(fake)[1]
        self.assertEqual((sum(p.endswith("statistics") for p in fake.paths), book["rows"]), (d.EMPTY, []))
        self.assertLessEqual(len(book["pool"]), d.POOL)


if __name__ == "__main__":
    unittest.main()
