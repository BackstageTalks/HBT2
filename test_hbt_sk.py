import os
from pathlib import Path
import unittest
from unittest import mock
import hbt
import hbt_sk
import hbt_offer as offer
import hbt_pulse
from test_hbt_daily import Prices, game, TEAMS, NOON
from test_hbt_offer import fixture, quote, DAY
from test_hbt_model import season

class StrictSK(unittest.TestCase):
    def setUp(self):
        self.fx = fixture(1, "de-hbl:starvale", "de-hbl:moonforge", league="de-hbl")
        self.env = mock.patch.dict(os.environ, {hbt_sk.FLAG: "on"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_native_capture_and_generic_no_calls(self):
        t = Prices()
        t.setUp()
        rows, used, notes, info = t.collect(nike_sk=[[game()]], tipsport=[[game()]], fortuna_sk=[[game(league="1. Nemecko - muži")]])
        self.assertEqual(len(t.fake.urls),2)
        self.assertTrue(all("/tipsport/" not in x for x in t.fake.urls))
        self.assertEqual(t.saved[0]["calls"],2*(hbt_pulse.PAGES+1))
        self.assertEqual({q["bookmaker"] for q in rows},{"Niké SK","Fortuna SK"})
        self.assertTrue(all(hbt_sk.verified(x) for x in rows))
        self.assertTrue(all("1x2" in x and "total" in x for x in rows))

    def test_explicit_foreign_and_generic_capture_rejected(self):
        for endpoint,g in [("nike-sk",game(bookmakerCountry="CZ")),("fortuna-sk",game(market_country="PL")),("tipsport",game())]:
            self.assertEqual(hbt_pulse.parse(endpoint,[g],[self.fx],TEAMS,NOON)[0],[])

    def test_both_markets_require_native_proof(self):
        e=hbt.event(self.fx)
        native=hbt_pulse.parse("nike-sk",[game()],[self.fx],TEAMS,NOON)[0][0]
        self.assertTrue(hbt_sk.verified(native))
        winner,goals=offer.market(e,[native],NOON)
        self.assertEqual(winner["bookmaker"]["home"],"Niké SK")
        self.assertEqual(goals["bookmaker"]["over"],"Niké SK")
        for bad in [dict(native,sk_source=None),dict(native,bookmaker="Tipsport"),dict(native,bookmaker="Niké"),
                    dict(native,sk_source=dict(native["sk_source"],market_country="CZ")),
                    dict(native,sk_source=dict(native["sk_source"],endpoint=["nike-sk"])),
                    dict(native,sk_source=dict(native["sk_source"],endpoint="tipsport")),
                    dict(native,sk_source=dict(native["sk_source"],provider="other"))]:
            self.assertEqual(offer.market(e,[bad],NOON),(None,None))
            self.assertEqual(offer.market(e,[native,bad],NOON),(winner,goals))

    def test_issued_legacy_pick_preserved(self):
        fx=[fixture(1,"t00","t11")]
        q=quote(1,1.3,12,6)
        with mock.patch.dict(os.environ,{hbt_sk.FLAG:"off"}):
            ledger,_=offer.offer(season(),fx,[q],NOON)
        self.assertTrue(ledger["picks"])
        new,_=offer.offer(season(),fx,[q],NOON,ledger)
        self.assertEqual(new["picks"],ledger["picks"])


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
