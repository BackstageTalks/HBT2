from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

import hbt
import hbt_daily
import hbt_display
import hbt_offer as o
import hbt_pulse
from test_hbt_model import T0, season
from test_hbt_offer import DAY, NOON, fixture, played, quote

START = DAY + timedelta(hours=18)
TEAMS = {f"de-hbl:{k}": {"name": n, "aliases": [n]} for k, n in
         (("starvale", "AC Starvale"), ("moonforge", "BC Moonforge"), ("dammerhain", "Frisch Auf Dämmerhain"), ("dreamridge", "HC Dreamridge"))}


def z(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def sel(**odds):
    return [{"canonicalOutcome": k, "odds": v, "isActive": True, "suspended": False} for k, v in odds.items()]


def market(kind, line=None, period="FULL_TIME", **odds):
    return dict({"canonicalMarket": kind, "period": period, "isActive": True, "suspended": False, "selections": sel(**odds)},
                **({} if line is None else {"line": line}))


def game(home="AC Starvale", away="BC Moonforge", start=START, league="Germany men", markets=None, **more):
    return dict({"league": league, "home": home, "away": away, "live": False, "startTime": z(start), "updatedAt": z(NOON), "markets": markets or [
        market("MATCH_RESULT", HOME=1.4, DRAW=11, AWAY=3.4), market("MATCH_RESULT", period="FIRST_HALF", HOME=1.6, DRAW=7, AWAY=3),
        market("OVER_UNDER", 55.5, OVER=1.5, UNDER=2.4), market("OVER_UNDER", 57.5, OVER=1.9, UNDER=1.85)]}, **more)


class Fake:
    """Answers by bookmaker; a list of pages, an HTTP code or an exception."""
    def __init__(self, **books):
        self.books, self.urls = books, []

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        book, page = request.full_url.split("/")[4], int(request.full_url.rsplit("=", 1)[1])
        answer = self.books.get(book.replace("-", "_"), [[]])
        if isinstance(answer, int):
            raise HTTPError(request.full_url, answer, "secret", {}, None)
        return io.BytesIO(json.dumps({"events": answer[page - 1], "hasNextPage": page < len(answer)}).encode())


class Offer(unittest.TestCase):
    """The four faults found in the review of the first version."""
    def setUp(self):
        self.rows = season()

    def test_goals_added_when_totals_come_later(self):
        fx, one = [fixture(2, "t01", "t05")], quote(2, 1.9, 9, 2.0)
        for first in ([], [one]):
            a, _ = o.offer(self.rows, fx, first, NOON)
            b, _ = o.offer(self.rows, fx, [dict(one, total={"line": 60.5, "over": 1.9, "under": 1.9})], NOON, a)
            self.assertEqual(b["picks"][:len(a["picks"])], a["picks"])
            self.assertIn("GOALS", {p["section"] for p in b["picks"]})
            self.assertEqual(o.offer(self.rows, fx, [dict(one, total={"line": 60.5, "over": 1.9, "under": 1.9})], NOON, b)[0], b)
            done, r = o.settle(played(self.rows, 2, "t01", "t05", 31, 30), b, DAY + timedelta(days=1))
            self.assertEqual((r["priced_matches"], r["goals_log_loss"]["matches"]), (1, 1))
            self.assertLess(r["goals_log_loss"]["model"], r["goals_log_loss"]["market"])

    def test_newest_quote_is_chosen_by_time_not_by_text(self):
        e = hbt.event(fixture(1, "t00", "t11"))
        old = dict(quote(1, 1.5, 9, 3.2), observed_utc="2025-10-01T11:59:59Z")
        new = dict(quote(1, 1.6, 9, 3.0), observed_utc="2025-10-01T11:59:59.500000+00:00")
        for order in ([old, new], [new, old]):
            self.assertEqual(o.market(e, order, NOON)[0]["odds"]["home"], 1.6)

    def test_goals_clv_uses_the_issued_line(self):
        a, _ = o.offer(self.rows, [fixture(2, "t01", "t05")], [quote(2, 1.9, 9, 2.0, total={"line": 60.5, "over": 1.9, "under": 1.9})], NOON)
        late = DAY + timedelta(hours=17.5)
        close = [quote(2, 1.9, 9, 2.0, b, late, {"line": 61.5, "over": 1.9, "under": 1.9}) for b in ("x", "y")]
        rows = played(self.rows, 2, "t01", "t05", 31, 30)
        pick = lambda q: next(p for p in o.settle(rows, a, DAY + timedelta(days=1), q)[0]["picks"] if p["section"] == "GOALS")
        self.assertEqual(pick(close)["clv_missing"], "no_closing_price_of_this_line")
        self.assertIn("clv", pick(close + [quote(2, 1.9, 9, 2.0, "z", late, {"line": 60.5, "over": 1.5, "under": 2.5})]))

    def test_proven_needs_200_good_results(self):
        report = {"sections": {"TOP": {"settled": 199, "roi": .1, "clv": .1, "clv_picks": 199}}, "goals_log_loss": {"matches": 0}}
        self.assertEqual(o.proven(report), [])
        report["sections"]["TOP"]["settled"] = 200
        report["goals_log_loss"] = {"matches": 200, "model": .68, "market": .69}
        self.assertEqual(o.proven(report), ["TOP"])
        report["sections"]["GOALS"] = dict(settled=200, roi=-.01, clv=.02, clv_picks=100)
        self.assertEqual(o.proven(report), ["TOP"])
        report["sections"]["GOALS"]["roi"] = .01
        self.assertEqual(o.proven(report), ["TOP", "GOALS"])
        report["sections"]["TOP"]["clv"] = -.01
        self.assertEqual(o.proven(report), ["GOALS"])


class Prices(unittest.TestCase):
    def setUp(self):
        self.fx = [fixture(1, "de-hbl:starvale", "de-hbl:moonforge", league="de-hbl")]
        self.saved, self.waits = [], []

    def collect(self, usage=None, now=NOON, fixtures=None, key="secret", **books):
        self.fake = Fake(**books)
        with mock.patch.dict(os.environ, {hbt_pulse.KEY: key}):
            return hbt_pulse.collect(self.fx if fixtures is None else fixtures, TEAMS, usage or {}, lambda u: self.saved.append(dict(u)), now, self.fake, self.waits.append)

    def test_quotes_fit_the_offer(self):
        quotes, usage, notes, _ = self.collect(nike_sk=[[game()]], fortuna_sk=[[], [game(league="1. Nemecko - muži")]][1:])
        self.assertEqual((usage["calls"], notes, [q["bookmaker"] for q in quotes]), (3, [], ["Niké", "Fortuna"]))
        self.assertEqual(self.saved[0]["calls"], hbt_pulse.RUN)     # reserved before the first request
        self.assertEqual(hbt.validated_quotes(hbt.event(self.fx[0]), quotes[0], NOON)[1], "validated")
        self.assertEqual((quotes[0]["1x2"]["home"], quotes[0]["total"]), (1.4, {"line": 57.5, "over": 1.9, "under": 1.85}))

    def test_only_open_complete_prices(self):
        for bad in (dict(isActive=False), dict(suspended=True), dict(selections=sel(HOME=1.4, AWAY=3)), dict(selections=sel(HOME=1.4, DRAW=1, AWAY=3))):
            m = dict(market("MATCH_RESULT", HOME=1.4, DRAW=11, AWAY=3.4), **bad)
            self.assertEqual(self.collect(nike_sk=[[game(markets=[m])]])[0], [], bad)
        two = [market("MATCH_RESULT", HOME=1.4, DRAW=11, AWAY=3.4)] * 2
        for g in (game(markets=two), game(live=True), game(updatedAt=z(NOON - timedelta(hours=7))), game(updatedAt=None), game(updatedAt=z(NOON + timedelta(days=1))), game(start=START + timedelta(hours=4))):
            self.assertEqual(self.collect(nike_sk=[[g]])[0], [])

    def test_pages_wait_a_minute_and_stop(self):
        _, usage, _, _ = self.collect(nike_sk=[[game()], [], [game()]])
        self.assertEqual((usage["calls"], self.waits), (4, [hbt_pulse.GAP]))
        _, usage, notes, info = self.collect(nike_sk=[[game()]] * 20)
        self.assertEqual((usage["calls"], notes), (hbt_pulse.PAGES + 2, []))
        self.assertIn("Niké: more than", str(info))

    def test_one_retry_and_the_key_stays_hidden(self):
        quotes, usage, notes, info = self.collect(nike_sk=429, tipsport=500, fortuna_sk=403)
        self.assertEqual((quotes, usage["calls"], notes), ([], 5, ["prices: no bookmaker answered well"]))
        self.assertNotIn("secret", str((notes, info, usage)))

    def test_no_needless_or_unlimited_calls(self):
        for more in (dict(fixtures=[]), dict(now=START + timedelta(minutes=1)), dict(key=""), dict(now=NOON - timedelta(days=1)),
                     dict(usage={"day": str(DAY.date()), "calls": hbt_pulse.CALLS_A_DAY - hbt_pulse.RUN + 1})):
            self.collect(nike_sk=[[game()]], **more)
            self.assertEqual(self.fake.urls, [], more)

    def test_month_is_counted_paced_and_stops_at_500(self):
        today, month = str(DAY.date()), str(DAY.date())[:7]
        self.assertEqual(hbt_pulse.MONTH, 500)
        self.assertEqual([hbt_pulse.pace(date(2027, *d)) for d in ((1, 1), (1, 31), (2, 14), (2, 28))], [16, 500, 250, 500])
        _, usage, _, _ = self.collect(nike_sk=[[game()]])
        self.assertEqual((usage["month"], usage["month_calls"], self.saved[0]["month_calls"]), (month, 3, hbt_pulse.RUN))
        _, usage, _, _ = self.collect(usage={"day": "2000-01-01", "calls": 9, "month": month, "month_calls": 1}, nike_sk=[[game()]])
        self.assertEqual((usage["day"], usage["calls"], usage["month_calls"]), (today, 3, 4))
        _, usage, _, _ = self.collect(usage={"day": today, "calls": 3, "month": "2000-01", "month_calls": 500}, nike_sk=[[game()]])
        self.assertEqual((usage["calls"], usage["month_calls"]), (6, 3))
        for spent, word in ((hbt_pulse.pace(DAY.date()), "share of the month"), (hbt_pulse.MONTH - hbt_pulse.RUN + 1, "monthly limit"), ("x", "monthly limit")):
            quotes, _, notes, info = self.collect(usage={"month": month, "month_calls": spent}, nike_sk=[[game()]])
            self.assertEqual((quotes, self.fake.urls), ([], []), spent)
            self.assertIn(word, str((notes, info)))

    def test_the_month_is_the_utc_month_of_the_provider(self):
        late = datetime(2027, 1, 31, 23, 10, tzinfo=timezone.utc)      # already 1 February in Bratislava
        fx = [dict(self.fx[0], start_utc=z(datetime(2027, 2, 1, 18, tzinfo=timezone.utc)))]
        used = {"month": "2027-01", "month_calls": 500}
        _, usage, notes, _ = self.collect(usage=used, now=late, fixtures=fx, nike_sk=[[game()]])
        self.assertEqual((self.fake.urls, usage["month"], usage["month_calls"]), ([], "2027-01", 500))
        self.assertIn("monthly limit", str(notes))
        _, _, _, info = self.collect(usage=dict(used, month_calls=10), now=late + timedelta(minutes=25), fixtures=fx, nike_sk=[[game()]])
        self.assertEqual(self.fake.urls, [])
        self.assertIn("month ends", str(info))
        _, usage, _, _ = self.collect(usage=used, now=late + timedelta(hours=1), fixtures=fx, nike_sk=[[game()]])
        self.assertEqual((len(self.fake.urls), usage["month"], usage["month_calls"]), (3, "2027-02", 3))

    def test_other_match_is_reported_not_guessed(self):
        quotes, _, _, info = self.collect(nike_sk=[[game("AC Starvale", "HC Dreamridge")]])
        self.assertEqual((quotes, "not joined" in str(info)), ([], True))
        index = hbt_pulse.team_index(TEAMS, "de-hbl")
        self.assertIsNone(hbt_pulse.find("HC Mistgrove", index))
        self.assertIsNone(hbt_pulse.find("AC Starvale Ž", index))
        self.assertEqual(hbt_pulse.find("Frisch Auf Dammerhain", index), "de-hbl:dammerhain")

    def test_new_league_name_needs_teams_time_and_a_free_league(self):
        women = {k.replace("de-hbl", "de-women"): v for k, v in TEAMS.items()}
        fx = [fixture(1, "de-women:starvale", "de-women:moonforge", league="de-women")]
        parse = lambda fixtures, teams, **g: hbt_pulse.parse("nike-sk", [game("AC Starvale w.", "BC Moonforge w.", league="1. Nemecko - ženy", **g)], fixtures, teams, NOON)
        self.assertEqual([q["event_id"] for q in parse(fx, women)[0]], ["f1"])
        self.assertEqual(parse(fx, women, start=START + timedelta(hours=4)), ([], []))
        self.assertEqual(parse(self.fx, TEAMS), ([], []))       # Niké has its own name for the men's league

    def test_time_day_and_second_match(self):
        parse = lambda games, fixtures: [q["event_id"] for q in hbt_pulse.parse("nike-sk", games, fixtures, TEAMS, NOON)[0]]
        one, two = self.fx[0], dict(self.fx[0], event_id="f2", start_utc=(START + timedelta(hours=2)).isoformat())
        self.assertEqual(parse([game()], [one, two]), ["f1"])
        self.assertEqual(parse([game()], [two]), [])
        self.assertEqual(parse([game(start=START - timedelta(minutes=30))], [one]), ["f1"])
        self.assertEqual(parse([game(start=START - timedelta(minutes=46))], [one]), [])
        self.assertEqual(parse([game()], [one, dict(one, event_id="f3")]), [])
        self.assertEqual(parse([game(), game()], [one]), [])

    def test_women_never_get_a_price_of_men(self):
        men = {k.replace("de-hbl", "nl-eredivisie"): v for k, v in TEAMS.items()}
        women = {k.replace("de-hbl", "nl-women"): v for k, v in TEAMS.items()}
        fx = lambda l: [fixture(1, f"{l}:starvale", f"{l}:moonforge", league=l)]
        parse = lambda g, l, teams: len(hbt_pulse.parse("nike-sk", [g], fx(l), teams, NOON)[0])
        self.assertEqual(parse(game("AC Starvale Women", "BC Moonforge Women", league="Holland"), "nl-eredivisie", men), 0)
        self.assertEqual(parse(game(league="Holland women"), "nl-eredivisie", men), 0)
        self.assertEqual(parse(game(league="Holland women"), "nl-women", women), 1)
        self.assertEqual(parse(game(league="Holland"), "nl-eredivisie", men), 1)
        self.assertEqual(parse(game(league="Holland"), "nl-women", women), 0)
        self.assertEqual(parse(game("Starvale Reserve", league="Holland"), "nl-eredivisie", men), 0)       # one shared word is not enough

    def test_women_of_a_known_league(self):
        teams = {k.replace("de-hbl", "de-2women"): v for k, v in TEAMS.items()}
        fx = [fixture(1, "de-2women:starvale", "de-2women:moonforge", league="de-2women")]
        parse = lambda *names, league="Germany 2. Bundesliga Women": len(hbt_pulse.parse("nike-sk", [game(*names, league=league)], fx + self.fx, {**teams, **TEAMS}, NOON)[0])
        self.assertEqual((parse("AC Starvale w.", "BC Moonforge ž."), parse("AC Starvale w.", "BC Moonforge w.", league="Germany men")), (1, 0))

    def test_second_and_youth_teams_are_other_teams(self):
        parse = lambda *names, league="Germany men", fx=self.fx, teams=TEAMS: len(hbt_pulse.parse("nike-sk", [game(*names, league=league)], fx, teams, NOON)[0])
        self.assertEqual(parse(), 1)
        for name in ("BC Moonforge II", "BC Moonforge 2", "BC Moonforge B", "BC Moonforge U19", "BC Moonforge Reserves", "Moonforge jun."):
            self.assertEqual(parse("AC Starvale", name), 0, name)
        two = dict(TEAMS, **{"de-hbl:b": {"name": "BC Moonforge II", "aliases": []}})
        index = hbt_pulse.team_index(two, "de-hbl")
        self.assertEqual([hbt_pulse.find(n, index) for n in ("BC Moonforge", "Moonforge B")], ["de-hbl:moonforge", "de-hbl:b"])
        nl = {k.replace("de-hbl", "nl-eredivisie"): v for k, v in TEAMS.items()}
        fx = [fixture(1, "nl-eredivisie:starvale", "nl-eredivisie:moonforge", league="nl-eredivisie")]
        self.assertEqual([parse(league=l, fx=fx, teams=nl) for l in ("Holland", "Holland Cup", "U19 Friendly Cup", "Holland U19", "Belgium")], [1, 0, 0, 0, 0])

    def test_a_closed_second_offer_leaves_no_price(self):
        closed = game(markets=[dict(market("MATCH_RESULT", HOME=1.4, DRAW=11, AWAY=3.4), suspended=True)])
        self.assertEqual(self.collect(nike_sk=[[game(), closed]])[0], [])

    def test_invented_aliases_of_the_bookmakers(self):
        teams = json.loads(hbt.FIXTURES.joinpath("teams.json").read_text(encoding="utf-8"))
        for league, name, key in (("se-handbollsligan", "Aurora HK", "aurora"), ("se-handbollsligan", "Frosthaven IF HF", "frosthaven"), ("dk-herreligaen", "FCG", "frostcliff"),
                                  ("de-hbl", "ASV", "ashvale"), ("fr-starligue", "PLUC", "plumvale"), ("es-asobal", "BM Embercliff", "embercliff"),
                                  ("dk-herreligaen", "Stardrift AGF", "stardrift"), ("dk-herreligaen", "Northmeadow", "northmeadow")):
            self.assertEqual(hbt_pulse.find(name, hbt_pulse.team_index(teams, league)), f"{league}:{key}")


class Daily(unittest.TestCase):
    def test_unknown_ledger_stops_before_collection(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            old = dict(o.empty(), version="hbt-offer-v5")
            hbt_daily.save(state / "ledger.json", old)
            with mock.patch.object(hbt_daily.subprocess, "run") as collect:
                with self.assertRaisesRegex(ValueError, "unknown ledger"):
                    hbt_daily.run(state, {}, NOON)
                collect.assert_not_called()
            self.assertEqual(hbt_daily.load(state / "ledger.json", None), old)

    def test_two_days(self):
        rows = season()
        teams = {t: {"name": t.upper(), "aliases": [t]} for t in {r["home_team_id"] for r in rows}}
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            hbt_daily.hdb_update.save(state / "scores.csv", [dict(r, start_utc=r["start_utc"].isoformat()) for r in rows])
            hbt_daily.save(state / "fixtures.json", [fixture(1, "t00", "t11"), fixture(2, "t01", "t05")])
            hbt_daily.save(state / "quotes.json", [quote(1, 1.3, 12, 6)])
            def step(now, prices=(), clock=None):
                with mock.patch.object(hbt_pulse, "collect", lambda *a: (list(prices), {}, [], [])):
                    return hbt_daily.run(state, teams, now, update=False, clock=clock)
            self.assertEqual(step(NOON)["picks_today"]["TOP"], 0)       # a stored price makes no pick
            late = lambda: START - timedelta(minutes=5)
            self.assertEqual(step(NOON, [quote(1, 1.3, 12, 6)], late)["picks_today"]["TOP"], 0)     # the clock after the reading counts
            (state / "ledger.json").unlink()
            first = step(NOON, [quote(1, 1.3, 12, 6)])
            self.assertEqual((first["picks_today"], first["proven"], first["notes"]), ({"TOP": 1, "GOALS": 0}, [], []))
            ledger = (state / "ledger.json").read_text()
            step(NOON + timedelta(hours=1))
            self.assertEqual((state / "ledger.json").read_text(), ledger)
            board = hbt_display.board(json.loads(ledger), teams, NOON)
            shown = board["cards"]["daily"][str(DAY.date())]
            self.assertEqual((shown[0]["players"], shown[0]["side"], shown[0]["rank"], shown[0]["price"]), (["T00", "T11"], 0, 1, 1.3))
            self.assertEqual(set(board["cards"]), {"daily", "goals"})
            self.assertEqual(len(step(NOON + timedelta(days=4))["look"]), 2)    # results are missing
            after = [dict(r, start_utc=r["start_utc"].isoformat()) for r in played(rows, 1, "t00", "t11", 33, 20)]
            hbt_daily.hdb_update.save(state / "scores.csv", after)
            step(NOON + timedelta(days=1))
            settled = hbt_daily.load(state / "ledger.json", None)
            hbt_daily.save(state / "ledger.json", dict(settled, version="hbt-offer-v3"))
            for _ in range(2):
                step(NOON + timedelta(days=1))
                self.assertEqual(hbt_daily.load(state / "ledger.json", None), settled)
            board = hbt_display.board(json.loads((state / "ledger.json").read_text()), teams, NOON + timedelta(days=1))
            self.assertEqual(board["cards"]["daily"][str(DAY.date())][0]["score"], [33, 20])

    def test_added_pick_stays_below_and_is_marked(self):
        base = dict(section="TOP", league="demo", home_team_id="a", away_team_id="b", side="home", odds=1.4, start_utc=START.isoformat())
        picks = [dict(base, event_id="late", rank=.95, probability=.95, issued_utc=(NOON + timedelta(hours=1)).isoformat()),
                 dict(base, event_id="low", rank=.71, probability=.71, issued_utc=NOON.isoformat()),
                 dict(base, event_id="void", rank=.8, probability=.8, issued_utc=NOON.isoformat(), result="void", score=[1, 2])]
        teams = {"a": {"name": "A"}, "b": {"name": "B"}}
        got = hbt_display.board({"picks": picks, "forecasts": []}, teams, NOON + timedelta(hours=2))["cards"]["daily"][str(DAY.date())]
        self.assertEqual([(r["probability"], r.get("added", False), r.get("excluded", False), r["score"]) for r in got],
                         [(.8, False, True, None), (.71, False, False, None), (.95, True, False, None)])


    def test_the_page_gets_the_bookmaker_of_the_issued_price(self):
        base = dict(section="TOP", league="demo", home_team_id="a", away_team_id="b", side="home", odds=1.4, rank=.7, probability=.7,
                    start_utc=START.isoformat(), issued_utc=NOON.isoformat())
        names = ["Niké", "Fortuna", "Tipsport", "Fortuna SK", "Other", None]
        picks = [dict(base, event_id=str(n), **({"bookmaker": b} if b else {})) for n, b in enumerate(names)]
        got = hbt_display.board({"picks": picks}, {"a": {"name": "A"}, "b": {"name": "B"}}, NOON)["cards"]["daily"][str(DAY.date())]
        self.assertEqual([r.get("book") for r in got], ["Niké SK", "Fortuna SK", "Tipsport", "Fortuna SK", None, None])


if __name__ == "__main__":
    unittest.main()
