from unittest import mock
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import csv
import json
from pathlib import Path
import tempfile
import unittest

import hbt
import hdb_update as hdb

NOW = datetime(2026, 12, 23, 22, tzinfo=timezone.utc)
TEAMS = json.loads(hbt.FIXTURES.joinpath("teams.json").read_text(encoding="utf-8"))


def game(home="AC Starvale", away="BC Moonforge", hours=-5, score=(30, 28), identifier="hbl:1"):
    return hdb.row(identifier, NOW + timedelta(hours=hours), home, away, list(score) if score else None)


class Update(unittest.TestCase):
    def merge(self, *rows, stored=(), league="de-hbl"):
        return hdb.merge(list(stored), {league: list(rows)}, TEAMS, NOW)

    def test_new_result_then_nothing(self):
        new, ahead, problems = self.merge(game())
        self.assertEqual([(r["home_team_id"], r["home_goals"], r["away_goals"]) for r in new], [("de-hbl:starvale", 30, 28)])
        self.assertEqual((ahead, problems), ([], []))
        self.assertEqual(self.merge(game(), stored=new), ([], [], []))
        other = game(identifier="profixio:9")   # the same match under the id of another source
        self.assertEqual(self.merge(other, stored=new), ([], [], []))

    def test_only_the_same_source_corrects_a_recent_result(self):
        stored, _, _ = self.merge(game())
        before = deepcopy(stored)
        new, _, problems = self.merge(game(score=(31, 28), identifier="profixio:9"), stored=stored)
        self.assertEqual((new, stored, len(problems)), ([], before, 1))
        self.assertEqual((self.merge(game(score=(31, 28)), stored=stored), stored[0]["home_goals"]), (([], [], []), 31))
        stored, _, _ = self.merge(game(hours=-24 * 15))
        self.assertEqual((len(self.merge(game(score=(31, 28), hours=-24 * 15), stored=stored)[2]), stored[0]["home_goals"]), (1, 30))

    def test_a_failed_league_keeps_its_fixtures(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            hdb.save(root / "scores.csv", [])
            (root / "teams.json").write_text("{}")
            ahead = [dict(event_id=f"x:{l}", league=l, start_utc="2099-01-01T18:00:00+00:00", home_team_id="a", away_team_id="b", phase="regular") for l in ("de-hbl", "es-asobal")]
            (root / "fixtures.json").write_text(json.dumps(ahead))
            def broken(year):
                raise TimeoutError
            sources = {"de-hbl": broken, "es-asobal": lambda year: [game(hours=9999)]}
            with mock.patch.object(hdb, "SOURCES", sources), mock.patch.object(hdb.time, "sleep"), mock.patch("builtins.print"), \
                    mock.patch("sys.argv", ["x"] + [y for n in ("scores", "teams", "fixtures") for y in (f"--{n}", str(root / (n + (".csv" if n == "scores" else ".json"))))]):
                hdb.main()
            self.assertEqual([f["league"] for f in json.loads((root / "fixtures.json").read_text())], ["de-hbl"])

    def test_only_reads_the_asked_league_and_keeps_the_other_fixtures(self):
        with tempfile.TemporaryDirectory() as folder:
            root, read = Path(folder), []
            hdb.save(root / "scores.csv", [])
            (root / "teams.json").write_text("{}")
            (root / "fixtures.json").write_text(json.dumps([dict(event_id="x", league="es-asobal", start_utc="2099-01-01T18:00:00+00:00")]))
            sources = {l: lambda year, l=l: read.append(l) or [game(hours=9999)] for l in ("de-hbl", "es-asobal")}
            with mock.patch.object(hdb, "SOURCES", sources), mock.patch("builtins.print"), \
                    mock.patch("sys.argv", ["x", "--only", "de-hbl", "--scores", str(root / "scores.csv"), "--teams", str(root / "teams.json"), "--fixtures", str(root / "fixtures.json")]):
                hdb.main()
            self.assertEqual((read, "x" in [f["event_id"] for f in json.loads((root / "fixtures.json").read_text())]), (["de-hbl"], True))

    def test_playoff_meeting_live_score_and_forfeit_are_left_out(self):
        stored, _, _ = self.merge(game(hours=-2000))
        self.assertEqual(self.merge(game(identifier="hbl:2"), stored=stored), ([], [], []))
        self.assertEqual(self.merge(game(hours=-1)), ([], [], []))
        for score in ((0, 0), (10, 0), (0, 20)):
            self.assertEqual(self.merge(game(score=score)), ([], [], []))

    def test_fixtures_and_unknown_team(self):
        new, ahead, problems = self.merge(game(hours=20, score=None), game(home="Invented Club", hours=30, score=None))
        self.assertEqual([(f["home_team_id"], f["phase"]) for f in ahead], [("de-hbl:starvale", "regular")])
        self.assertEqual((new, len(problems)), ([], 1))

    def test_german_page(self):
        team = lambda name, home, goals: {"name": name, "isHome": home, "score": goals}
        base = {"fixtureType": "REGULAR", "startTimeUTC": "2026-12-23T18:00:00", "fixtureId": "a", "status": {"value": "CONFIRMED"},
                "competitors": [team("BC Moonforge", False, "28"), team("AC Starvale", True, "30")]}
        body = json.dumps({"data": {"fixtures": [base, {**base, "status": {"value": "IN_PROGRESS"}}, {**base, "startTimeUTC": None}]}})
        self.assertEqual([(r["home"], r["score"]) for r in hdb.german(body)], [("AC Starvale", [30, 28])])

    def test_swedish_page(self):
        club = lambda name: f'<a href="x/leagueid1/teams/7">\n<!--[if BLOCK]><![endif]-->\n {name} </a>'
        card = lambda n, extra: (f'<li wire:key="listkamp_{n}"> Dec 21, 2026 <b>19:00</b>' + club("Frosthaven IF HF") + club("IFK Amberfield")
                                 + f"homegoals: '28' awaygoals: '23' {extra}")
        body = ("Season 2026-27" + card(1, "hasResult: true") + card(2, "hasResult: true hasOvertime: true") + card(3, "hasResult: false")).encode()
        rows = hdb.swedish(body, 2026)
        self.assertEqual([r["score"] for r in rows], [[28, 23], None, None])
        self.assertEqual(rows[0]["start"].isoformat(), "2026-12-21T18:00:00+00:00")
        with self.assertRaises(ValueError):
            hdb.swedish(body, 2027)

    def test_stored_file(self):
        rows = hbt.scores(hbt.FIXTURES / "synthetic-hdb.csv")
        self.assertEqual(len(rows), 12)
        self.assertLessEqual({r[k] for r in rows for k in ("home_team_id", "away_team_id")}, set(TEAMS))
        with tempfile.TemporaryDirectory() as folder:   # saving keeps every byte
            target = Path(folder) / "scores.csv"
            with open(hbt.FIXTURES / "synthetic-hdb.csv", encoding="utf-8", newline="") as file:
                hdb.save(target, list(csv.DictReader(file)))
            self.assertEqual(target.read_bytes(), (hbt.FIXTURES / "synthetic-hdb.csv").read_bytes())


if __name__ == "__main__":
    unittest.main()
