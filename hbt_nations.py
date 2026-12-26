"""National teams for the championship.

Private national-team history: senior matches, goals after 60 minutes. at: 1 the first team
played at home, -1 the second one did, 0 neutral. The championship itself comes with the daily feed as league LEAGUE.
Only home advantage and the memory differ from the club model. TOP only, no goals category.
"""
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

import hbt_model as v1
from hbt_runtime import CONFIG, private_path

LEAGUE = "wc-men"
HOST = CONFIG["nation_host"]
FIRST = datetime(2027, 1, 10, tzinfo=timezone.utc)      # everything older is in nations.csv
SPREAD = timedelta(minutes=45)      # bookmakers must agree on the start


class Config(v1.Config):
    half_life = CONFIG["nations"]["half_life"]
    half_life_total = CONFIG["nations"]["half_life_total"]
    season_total = CONFIG["nations"]["season_total"]
    max_age = CONFIG["nations"]["max_age"]
    prior_margin = CONFIG["nations"]["prior_margin"]
    newcomer = CONFIG["nations"]["newcomer"]
    home = tuple(CONFIG["nations"]["home"])
    level = tuple(CONFIG["nations"]["level"])
    uneven = tuple(CONFIG["nations"]["uneven"])


class Model(v1.Model):
    def __init__(self):
        super().__init__(Config)

    def predict(self, home, away):
        return super().predict(home, away, at=(home == HOST) - (away == HOST))


def history(path=None):
    """Results in the shape of hbt.scores() and the names of the teams."""
    path = path or private_path("data/nations.csv")
    rows, teams = [], {}
    with path.open(encoding="utf-8", newline="") as source:
        for r in csv.DictReader(source):
            home, away = f"{LEAGUE}:{r['home_id']}", f"{LEAGUE}:{r['away_id']}"
            teams[home], teams[away] = r["home"], r["away"]
            rows.append(dict(event_id=r["event_id"], league=LEAGUE, start_utc=datetime.fromisoformat(r["start_utc"]), home_team_id=home,
                             away_team_id=away, home_goals=int(r["home_goals"]), away_goals=int(r["away_goals"]), at=int(r["at"])))
    return rows, {k: {"name": n, "aliases": [n]} for k, n in teams.items()}


def join(rows, fixtures):
    """Feed rows and fixtures of the championship: its older qualifiers are already in the history."""
    rows = [dict(r, at=(r["home_team_id"] == HOST) - (r["away_team_id"] == HOST)) if r["league"] == LEAGUE else r
            for r in rows if r["league"] != LEAGUE or r["start_utc"] >= FIRST]
    fixtures = [dict(f, phase="regular") if f["league"] == LEAGUE else f        # knock-out prices are for 60 minutes too
                for f in fixtures if f["league"] != LEAGUE or datetime.fromisoformat(f["start_utc"]) >= FIRST]
    return rows, fixtures


def retime(fixtures, quotes):
    """The source gives every championship match the same hour, so the bookmakers' start is used when they agree."""
    starts, ours = {}, {f["event_id"] for f in fixtures if f["league"] == LEAGUE}
    for q in quotes:
        if q["event_id"] in ours:
            starts.setdefault(q["event_id"], []).append(datetime.fromisoformat(q["book_start_utc"]))
    good = {k: min(v).isoformat() for k, v in starts.items() if max(v) - min(v) <= SPREAD}
    return ([dict(f, start_utc=good.get(f["event_id"], f["start_utc"])) for f in fixtures],
            [dict(q, start_utc=good.get(q["event_id"], q["start_utc"])) for q in quotes if q["event_id"] not in ours or q["event_id"] in good])
