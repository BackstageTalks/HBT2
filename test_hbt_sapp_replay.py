import unittest
from hbt_sapp_replay import DAYS, replay


class Trial(unittest.TestCase):
    def setUp(self):
        self.quota = dict(limit=100, used=94, remaining=6)
        self.key = dict(type="secret", plan="free", quota=self.quota)
        self.responses = {"/v2/key": (200, dict(data=self.key), None)}
        self.hdb = {}
        self.rows = []
        for i, day in enumerate(DAYS):
            start = day + "T12:00:00+00:00"
            row = dict(id=i+1, startTime=start, league=dict(id=7), home=dict(id=8),
                       away=dict(id=9), sport="handball", status=dict(type="finished"),
                       homeScore=dict(current=25, period1=11), awayScore=dict(current=28, period1=12))
            self.rows.append(row)
            self.hdb[7, 8, 9, start] = dict(final=(25, 28), half=None)
            meta = dict(date=day, sport="handball", page=0, complete=True, hasNextPage=bool(i))
            self.responses[f"/v2/fixtures?date={day}&sport=handball"] = (200, dict(data=[row], meta=meta), 5-i)
            root = f"/v2/fixtures/{i+1}/"
            item = dict(key="saves", home=dict(value=0), away=dict(value=4))
            stats = dict(periods=[dict(period="all", groups=[dict(items=[item])])])
            team = dict(players=[dict(player=dict(id=1), statistics=dict(goals=0))])
            self.responses[root+"statistics"] = (200, dict(data=stats), 3-2*i)
            self.responses[root+"lineups"] = (200, dict(data=dict(home=team, away=team)), 2-2*i)

    def check(self):
        return replay(self.responses, self.hdb, enabled=True)

    def test_default(self):
        self.assertEqual(replay({}, {})["simulated_requests"], 0)

    def test_full(self):
        r = self.check()
        self.assertEqual((r["simulated_requests"], r["remaining"], r["partial_days"]), (7, 0, 1))
        self.assertEqual(r["counts"], dict(final_confirmed=2, half_candidate=2,
                         saves=2, lineups=2, player_stats=2, details=2))
        self.assertNotIn("startTime", str(r))

    def test_invalid_quota(self):
        for value in (True, None, 5, "6", 7):
            self.quota["remaining"] = value
            self.assertEqual(self.check()["simulated_requests"], 1)

    def test_paid(self):
        self.key["plan"] = "business"
        self.assertEqual(self.check()["simulated_requests"], 1)

    def test_fail_closed(self):
        for code in (401, 402, 403, 429, 500, 301):
            self.responses["/v2/fixtures/1/statistics"] = (code, {}, 3)
            r = self.check()
            self.assertEqual((r["status"], r["simulated_requests"]), ("hold", 4))

    def test_unmatched(self):
        self.hdb.clear()
        self.assertEqual(self.check()["simulated_requests"], 3)

    def test_duplicate(self):
        self.rows[1]["id"] = 1
        self.assertEqual(self.check()["counts"]["ambiguous"], 2)

    def test_conflict(self):
        self.rows[0]["homeScore"]["current"] = 26
        for kind, remaining in (("statistics", 3), ("lineups", 2)):
            path = "/v2/fixtures/2/" + kind
            self.responses[path] = (*self.responses[path][:2], remaining)
        self.assertEqual(self.check()["counts"]["conflict"], 1)
        self.assertEqual(self.check()["simulated_requests"], 5)

    def test_unclear_remaining(self):
        self.responses["/v2/fixtures/1/statistics"] = (200, {}, None)
        self.assertEqual(self.check()["simulated_requests"], 4)
