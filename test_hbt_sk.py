from datetime import timedelta
import os
from pathlib import Path
import unittest
from unittest import mock

import hbt
import hbt_offer as offer
import hbt_pulse
import hbt_sk
from test_hbt_daily import Fake, game, TEAMS, NOON
from test_hbt_offer import fixture, played, quote, DAY
from test_hbt_model import season


class StrictSK(unittest.TestCase):
    def setUp(self):
        self.fx = fixture(1, "de-hbl:starvale", "de-hbl:moonforge", league="de-hbl")
        self.env = mock.patch.dict(os.environ, {hbt_sk.FLAG: "on"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_native_capture_and_generic_no_calls(self):
        fake = Fake(nike_sk=[[game()]], tipsport=[[game()]], fortuna_sk=[[game(league="1. Nemecko - muži")]])
        saved = []
        with mock.patch.dict(os.environ, {hbt_pulse.KEY: "synthetic"}):
            rows, used, notes, _ = hbt_pulse.collect([self.fx], TEAMS, {}, lambda u: saved.append(u["calls"]),
                                                    NOON, fake, lambda _: None)
        self.assertEqual((len(fake.urls), used["calls"], notes), (2, 2, []))
        self.assertTrue(all("/tipsport/" not in x for x in fake.urls))
        self.assertEqual(saved, [2 * (hbt_pulse.PAGES + 1), 2])
        self.assertEqual({q["bookmaker"] for q in rows}, {"Niké SK", "Fortuna SK"})
        self.assertTrue(all(hbt_sk.verified(x) for x in rows))
        self.assertTrue(all("1x2" in x and "total" in x for x in rows))

    def test_explicit_foreign_and_generic_capture_rejected(self):
        for endpoint, event in (("nike-sk", game(bookmakerCountry="CZ")),
                                ("fortuna-sk", game(league="1. Nemecko - muži", market_country="PL")),
                                ("tipsport", game(bookmakerCountry="SK"))):
            self.assertEqual(hbt_pulse.parse(endpoint, [event], [self.fx], TEAMS, NOON)[0], [])

    def test_strict_reservation_includes_research_and_all_retries(self):
        research = 3
        limit = hbt_pulse.CALLS_A_DAY - research - 2 * (hbt_pulse.PAGES + 1)
        for calls, expected in ((limit, 4), (limit + 1, 0)):
            with self.subTest(calls=calls), mock.patch.dict(os.environ, {hbt_pulse.KEY: "synthetic"}):
                fake = Fake(nike_sk=429, fortuna_sk=500)
                usage = {"day": str(DAY.date()), "calls": calls}
                saved = []
                rows, used, notes, _ = hbt_pulse.collect(
                    [self.fx], TEAMS, usage, lambda u: saved.append(u["calls"]),
                    NOON, fake, lambda _: None, lambda _: research)
                self.assertEqual((rows, len(fake.urls), used["calls"]), ([], expected, calls + expected))
                self.assertTrue(notes)
                self.assertEqual(saved, [hbt_pulse.CALLS_A_DAY - research, calls + expected] if expected else [])

    def test_foreign_duplicate_does_not_disambiguate_a_fixture(self):
        first, other = game(), game(bookmakerCountry="CZ")
        for pair in ([first, other], [other, first]):
            self.assertEqual(hbt_pulse.parse("nike-sk", pair, [self.fx], TEAMS, NOON)[0], [])

    def test_native_endpoint_cannot_override_conflicting_market_or_selection(self):
        for index in (0, 3):  # match result and full-time total
            for selection in (False, True):
                with self.subTest(index=index, selection=selection):
                    event = game(bookmakerCountry="SK")
                    market = event["markets"][index]
                    target = market["selections"][0] if selection else market
                    target["marketCountry"] = "CZ"
                    self.assertEqual(hbt_pulse.parse("nike-sk", [event], [self.fx], TEAMS, NOON)[0], [])

    def test_foreign_page_discards_earlier_pages_without_an_extra_request(self):
        for last in (dict(events=[], hasNextPage=False, bookmaker_country="CZ"),
                     dict(bookmakerCountry="CZ"), dict(events="bad", market_country="CZ")):
            pages = [dict(events=[game()], hasNextPage=True), last]
            with self.subTest(page=last), mock.patch.object(hbt_pulse, "ask", side_effect=pages) as ask:
                events, spent, problem = hbt_pulse.board("nike-sk", "synthetic", pause=lambda _: None)
                self.assertEqual((events, spent, ask.call_count), ([], 2, 2))
                self.assertTrue(problem)

    def test_bad_outcome_drops_only_that_market(self):
        for outcome in ([], {}, None):
            with self.subTest(outcome=outcome):
                event = game()
                event["markets"][0]["selections"][0]["canonicalOutcome"] = outcome
                rows, _ = hbt_pulse.parse("nike-sk", [event], [self.fx], TEAMS, NOON)
                self.assertEqual(len(rows), 1)
                self.assertNotIn("1x2", rows[0])
                self.assertIn("total", rows[0])

    def test_both_markets_require_native_proof(self):
        e = hbt.event(self.fx)
        native = hbt_pulse.parse("nike-sk", [game()], [self.fx], TEAMS, NOON)[0][0]
        self.assertTrue(hbt_sk.verified(native))
        winner, goals = offer.market(e, [native], NOON)
        self.assertEqual(winner["bookmaker"]["home"], "Niké SK")
        self.assertEqual(goals["bookmaker"]["over"], "Niké SK")
        source = native["sk_source"]
        for bad in [dict(native, sk_source=None), dict(native, bookmaker="Tipsport"), dict(native, bookmaker="Niké"),
                    dict(native, sk_source=dict(source, market_country="CZ")),
                    dict(native, sk_source=dict(source, endpoint=["nike-sk"])),
                    dict(native, sk_source=dict(source, endpoint="tipsport")),
                    dict(native, sk_source=dict(source, provider="other"))]:
            self.assertEqual(offer.market(e, [bad], NOON), (None, None))
            self.assertEqual(offer.market(e, [native, bad], NOON), (winner, goals))

    def test_explicit_country_must_agree_at_selection_too(self):
        e = hbt.event(self.fx)
        native = hbt_pulse.parse("nike-sk", [game()], [self.fx], TEAMS, NOON)[0][0]
        for field in ("bookmakerCountry", "bookmaker_country", "marketCountry", "market_country"):
            for value in ("CZ", None, "", ["SK"]):
                with self.subTest(field=field, value=value):
                    bad = dict(native, **{field: value})
                    self.assertFalse(hbt_sk.verified(bad))
                    self.assertEqual(offer.market(e, [bad], NOON), (None, None))
            self.assertTrue(hbt_sk.verified(dict(native, **{field: "SK"})))

    def test_rollback_counts_each_endpoint_once_for_both_markets(self):
        e = hbt.event(self.fx)
        for endpoint in ("nike-sk", "fortuna-sk"):
            event = game(league="Germany men" if endpoint == "nike-sk" else "1. Nemecko - muži")
            native = hbt_pulse.parse(endpoint, [event], [self.fx], TEAMS, NOON)[0][0]
            old = dict(native, observed_utc=(NOON - timedelta(minutes=5)).isoformat())
            with mock.patch.dict(os.environ, {hbt_sk.FLAG: "off"}):
                new = hbt_pulse.parse(endpoint, [event], [self.fx], TEAMS, NOON)[0][0]
                new["1x2"]["home"] = 1.5
                new["total"]["over"] = 2.0
                for order in ([old, new], [new, old]):
                    self.assertEqual(offer.market(e, order, NOON), offer.market(e, [new], NOON))
                bad = dict(native, marketCountry="CZ")
                self.assertEqual(offer.market(e, [bad, new], NOON), offer.market(e, [new], NOON))
            self.assertEqual(offer.market(e, [old, new], NOON), offer.market(e, [old], NOON))

    def test_both_sections_and_closing_prices_recheck_the_source(self):
        rows = season()
        fx = [fixture(1, "t00", "t11"), fixture(2, "t01", "t05")]
        raw = [quote(1, 1.3, 12, 6), quote(2, 6, 9, 1.3, total={"line": 60.5, "over": 1.9, "under": 1.9})]
        native = [dict(q, bookmaker="Niké SK", sk_source=hbt_sk.receipt("nike-sk", game())) for q in raw]
        bad = [dict(q, marketCountry="CZ") for q in native]
        self.assertEqual(offer.offer(rows, fx, bad, NOON)[0]["picks"], [])
        issued, _ = offer.offer(rows, fx, native, NOON)
        self.assertEqual({p["section"] for p in issued["picks"]}, {"TOP", "GOALS"})
        final = played(played(rows, 1, "t00", "t11", 33, 22), 2, "t01", "t05", 31, 30)
        for quotes, key in ((bad, "clv_missing"), (native, "clv")):
            closing = [dict(q, observed_utc=(DAY + timedelta(hours=17)).isoformat()) for q in quotes]
            done, _ = offer.settle(final, issued, DAY + timedelta(days=1), closing, verified_only=True)
            self.assertEqual(len(done["picks"]), len(issued["picks"]))
            for before, after in zip(issued["picks"], done["picks"]):
                self.assertIn(key, after)
                self.assertEqual({k: after[k] for k in before}, before)

    def test_issued_legacy_pick_preserved(self):
        fx = [fixture(1, "t00", "t11")]
        q = quote(1, 1.3, 12, 6)
        with mock.patch.dict(os.environ, {hbt_sk.FLAG: "off"}):
            ledger, _ = offer.offer(season(), fx, [q], NOON)
        self.assertTrue(ledger["picks"])
        new, _ = offer.offer(season(), fx, [q], NOON, ledger)
        self.assertEqual(new["picks"], ledger["picks"])

    def test_flag_is_strict_opt_in(self):
        for value in (None, '', 'off', 'true', 'ON', 'invalid'):
            with self.subTest(value=value), mock.patch.dict(os.environ, {}, clear=True):
                if value is not None:
                    os.environ[hbt_sk.FLAG] = value
                self.assertFalse(hbt_sk.enabled())
        self.assertTrue(hbt_sk.enabled())

    def test_runtime_workflow_steps_map_same_strict_flag(self):
        # Both entry points call offer.settle(), and daily also collects and
        # issues. Merely defining the repository variable does not export it.
        for filename, step, command in (
            ('daily.yml', 'Run and reserve usage before requests', 'python3 -m hbt_daily'),
            ('settle.yml', 'Settle verified final scores only', 'python3 -m hbt_settle'),
        ):
            with self.subTest(workflow=filename):
                workflow = (Path(__file__).parent / '.github/workflows' / filename).read_text()
                runtime = workflow.split('      - name: ' + step + '\n', 1)[1].split('      - name:', 1)[0]
                env, run = runtime.split('        run:', 1)
                self.assertIn('          HBT_SK_ONLY_ENABLED: ${{ vars.HBT_SK_ONLY_ENABLED }}', env.splitlines())
                self.assertIn(command, run)
