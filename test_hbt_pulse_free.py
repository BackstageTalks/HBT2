"""Offline dedicated Pulse slots through the real collector/board and daily-run entry."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError

import hbt_daily as daily
import hbt_pulse as p

NOW = datetime(2026, 12, 30, 8, tzinfo=timezone.utc)
FIX = [{"event_id": "synthetic", "start_utc": (NOW + timedelta(hours=2)).isoformat()}]
N, T, F = (p.FREE_SLOTS[b] for b in ("nike-sk", "tipsport", "fortuna-sk"))
ENV = {p.FREE_FLAG: "on", N: "key-n", T: "key-t", F: "key-f", p.KEY: "legacy"}


class FreeSlots(unittest.TestCase):
    def collect(self, env, usage=None, ask=None, save=None, now=NOW):
        usage = {} if usage is None else usage
        saved = []
        save = save or (lambda data: saved.append(deepcopy(data)))
        ask = ask or Mock(return_value={"events": [], "hasNextPage": False})
        with patch.dict(os.environ, env, clear=True), patch.object(p, "ask", ask), patch.object(p, "parse", return_value=([], [])):
            result = p.collect(FIX, {}, usage, save, now=now, pause=lambda _: None)
        return result, saved, ask

    def test_independent_reserved_before_request_and_cap(self):
        saved = []
        def ask(book, page, key, opener):
            slot = p.FREE_SLOTS[book]
            self.assertEqual(key, ENV[slot])
            self.assertGreater(saved[0]["free_usage"][slot]["2026-12"], 0)
            return {"events": [], "hasNextPage": False}
        r, _, get = self.collect(ENV, {"free_usage": {N: {"2026-12": 499}, T: {"2026-12": 500}}}, Mock(side_effect=ask), saved.append)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(r[1]["free_usage"], {N: {"2026-12": 500}, T: {"2026-12": 500}, F: {"2026-12": 1}})
        self.assertEqual(r[1]["calls"], 2)

    def test_missing_and_duplicate_no_fallback(self):
        r, saved, get = self.collect({p.FREE_FLAG: "on", p.KEY: "shared", N: "shared", T: "ok"})
        get.assert_called_once_with("tipsport", 1, "ok", None)
        self.assertTrue(any("duplicate_key" in x for x in r[3]))
        self.assertTrue(any("missing_key" in x for x in r[3]))
        self.assertEqual(set(r[1]["free_usage"]), {T})
        r, saved, get = self.collect({p.FREE_FLAG: "on", p.KEY: "shared"})
        get.assert_not_called()
        self.assertEqual(saved, [])

    def test_retry_hardstop_and_refusal(self):
        def ask(book, page, key, opener):
            if book == "nike-sk":
                raise HTTPError("", 429, "", {}, None)
            if book == "tipsport":
                raise HTTPError("", 401, "", {}, None)
            return {"events": [{}], "hasNextPage": True}
        r, _, get = self.collect(ENV, {"free_usage": {F: {"2026-12": 499}}}, Mock(side_effect=ask))
        self.assertEqual(get.call_count, 3)
        self.assertEqual(r[1]["free_usage"][F]["2026-12"], 500)
        self.assertEqual(r[1]["free_usage"][N]["2026-12"], 1)
        self.assertEqual(r[1]["free_usage"][T]["2026-12"], 1)

    def test_save_failure_never_calls(self):
        get = Mock()
        with self.assertRaises(RuntimeError):
            self.collect(ENV, ask=get, save=Mock(side_effect=RuntimeError("crash")))
        get.assert_not_called()

    def test_malformed_counter_fails_before_network(self):
        for ledger in ({N: {"2026-12": True}}, {N: {"2026-12": -1}}, {N: {"2026-12": 501}}, []):
            r, saved, get = self.collect(ENV, {"free_usage": ledger})
            get.assert_not_called()
            self.assertEqual(saved, [])

    def test_legacy_off_preserves_prior_month_ledger(self):
        old = {N: {"2026-12": 123}}
        r, saved, get = self.collect({p.KEY: "paid"}, {"day": "2026-12-29", "calls": 2, "free_usage": old})
        self.assertEqual(get.call_count, 3)
        self.assertEqual({c.args[2] for c in get.call_args_list}, {"paid"})
        self.assertEqual(r[1]["free_usage"], old)
        self.assertEqual(r[1]["calls"], 3)

    def test_month_boundary_block_after_reservation(self):
        saved, clock = [], Mock(side_effect=[NOW, NOW + timedelta(days=2), NOW + timedelta(days=2)])
        ask = Mock()
        with patch.dict(os.environ, ENV, clear=True), patch.object(p, "ask", ask), patch.object(p, "parse", return_value=([], [])):
            r = p.collect_free(FIX, {}, {"day": "2026-12-30", "calls": 0}, saved.append, clock,
                               None, lambda _: None, ("nike-sk",), 0)
        ask.assert_not_called()
        self.assertEqual(saved[0]["free_usage"][N]["2026-12"], 13)
        self.assertEqual(r[1]["free_usage"][N]["2026-12"], 0)
        self.assertTrue(any("period_changed" in x for x in r[3]))

    def test_actual_daily_entry_preserves_durable_callback(self):
        files = {"fixtures.json": FIX}
        durable = []
        def save(path, data):
            files[path.name] = deepcopy(data)
        def load(path, default):
            return deepcopy(files.get(path.name, default))
        def ask(book, page, key, opener):
            self.assertGreater(durable[0]["free_usage"][p.FREE_SLOTS[book]]["2026-12"], 0)
            return {"events": [], "hasNextPage": False}
        ledger = {"version": daily.hbt_offer.VERSION, "forecasts": [], "picks": []}
        settled = {"sections": {}, "priced_matches": 0, "log_loss": None, "goals_log_loss": None, "late": []}
        def keep():
            durable.append(deepcopy(files["usage.json"]))
        with patch.dict(os.environ, ENV, clear=True), patch.object(daily, "load", load), patch.object(daily, "save", save), \
             patch.object(daily.hbt, "scores", return_value=[]), patch.object(daily.hbt_feed, "load", return_value=([], [], {}, [])), \
             patch.object(daily.hbt_nations, "history", return_value=([], {})), patch.object(daily.hbt_nations, "join", return_value=([], [])), \
             patch.object(daily.hbt_nations, "retime", side_effect=lambda fixtures, fresh: (fixtures, fresh)), \
             patch.object(daily.hbt_offer, "empty", return_value=ledger), patch.object(daily.hbt_offer, "settle", return_value=(ledger, settled)), \
             patch.object(daily.hbt_offer, "offer", return_value=(ledger, {"day":"2026-12-30", "picks_today": {}, "skipped":{}})), \
             patch.object(daily.hbt_offer, "proven", return_value={}), patch.object(daily, "research_reserved", return_value=0), \
             patch.object(p, "ask", side_effect=ask) as get, patch.object(p, "parse", return_value=([], [])):
            daily.run(Path("synthetic"), {}, NOW, update=False, keep_usage=keep, pause=lambda _: None)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(len(durable), 2)
        self.assertEqual(durable[-1]["calls"], 3)


if __name__ == "__main__":
    unittest.main()
