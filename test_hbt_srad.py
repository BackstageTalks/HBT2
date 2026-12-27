"""Synthetic-only tests for the bounded SRAD handball evaluation."""
import copy
from datetime import datetime, date, timezone
from email.message import Message
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import hbt_srad as sr

NOW = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
DAY = date(2026, 12, 26)


def sample():
    return {"sport_event": {"id": "sr:sport_event:123", "start_time": "2026-12-26T14:00:00+00:00",
        "start_time_confirmed": True,
        "sport_event_context": {"sport": {"id": "sr:sport:6", "name": "Handball"},
                                "competition": {"id": "sr:competition:54", "name": "Fictional League"}},
        "competitors": [{"id": "sr:competitor:22", "name": "Fictional Alpha", "qualifier": "home"},
                        {"id": "sr:competitor:33", "name": "Fictional Beta", "qualifier": "away"}]},
        "sport_event_status": {"status": "closed", "match_status": "ended",
             "home_score": 30, "away_score": 28, "winner_id": "sr:competitor:22",
             "period_scores": [{"number": 1, "type": "regular_period", "home_score": 14, "away_score": 14},
                               {"number": 2, "type": "regular_period", "home_score": 16, "away_score": 14}]}}


def body(*rows):
    return json.dumps({"summaries": rows}).encode()


def env():
    return {"GITHUB_REPOSITORY": sr.CODE_REPO, "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "DATA_REPO": sr.DATA_REPO,
            "SPORT_SPLIT_ENABLED": "on", "HBT_SRAD_RESEARCH": "on",
            "HBT_SRAD_TRIAL_CONFIRMED": "true", "HBT_SRAD_INTERNAL_ONLY": "true",
            "HBT_SRAD_HEADROOM_CONFIRMED": "true", "HBT_SRAD_DATE": DAY.isoformat(),
            "GITHUB_RUN_ID": "123456", "GITHUB_RUN_ATTEMPT": "1"}


class TestPlan(unittest.TestCase):
    def test_exact_gate(self):
        self.assertEqual(sr.plan(env(), NOW), sr.Plan(DAY, "123456", "1"))

    def test_each_gate_required(self):
        for k in env():
            with self.subTest(k=k):
                e = env()
                e.pop(k)
                with self.assertRaises(sr.Hold):
                    sr.plan(e, NOW)

    def test_wrong_ref_repo_pr_reattempt(self):
        for k, v in (("GITHUB_REF", "refs/heads/draft"), ("GITHUB_REPOSITORY", "Other/Fork"),
                     ("DATA_REPO", "BackstageTalks/tbt"), ("GITHUB_EVENT_NAME", "pull_request"),
                     ("GITHUB_RUN_ATTEMPT", "2")):
            with self.subTest(k=k):
                e = env(); e[k] = v
                with self.assertRaises(sr.Hold):
                    sr.plan(e, NOW)

    def test_dates(self):
        for value in ("2026-12-27", "2026-12-28", "2026-11-26", "2026-02-31", "20261226",
                      "2026-12-26?limit=99999"):
            e = env(); e["HBT_SRAD_DATE"] = value
            with self.subTest(value=value), self.assertRaises(sr.Hold):
                sr.plan(e, NOW)

    def test_key_pop_no_fallback(self):
        e = {"SRAD": "synthetic-only-key", "ASH_T": "fake"}
        self.assertEqual(sr.selected_key(e), "synthetic-only-key")
        self.assertNotIn("SRAD", e)
        with self.assertRaises(sr.Hold):
            sr.selected_key(e)

    def test_key_malformed(self):
        for value in ("", "a\r\nOther: x", " trailing ", "ú"):
            e = {"SRAD": value}
            with self.subTest(value=value), self.assertRaises(sr.Hold):
                sr.selected_key(e)
            self.assertNotIn("SRAD", e)


class TestNormalize(unittest.TestCase):
    def test_native_unlinked(self):
        value = sr.normalize(sample(), DAY, NOW)
        self.assertEqual(value["provider_event_id"], "sr:sport_event:123")
        self.assertEqual(value["halves"], ((14, 14), (16, 14)))
        self.assertEqual((value["final_home"], value["final_away"]), (30, 28))
        self.assertIsNone(value["canonical_event_id"])

    def test_qualifier_order(self):
        row = sample()
        row["sport_event"]["competitors"].reverse()
        self.assertEqual(sr.normalize(row, DAY, NOW)["home_id"], "sr:competitor:22")

    def test_mismatch_and_absent_halves(self):
        row = sample()
        row["sport_event_status"]["period_scores"][0]["home_score"] = 20
        self.assertIsNone(sr.normalize(row, DAY, NOW)["halves"])
        row["sport_event_status"].pop("period_scores")
        self.assertIsNone(sr.normalize(row, DAY, NOW)["halves"])

    def test_duplicate_half_numbers_held(self):
        row = sample()
        row["sport_event_status"]["period_scores"][1]["number"] = 1
        self.assertIsNone(sr.normalize(row, DAY, NOW)["halves"])

    def test_named_half_and_order(self):
        row = sample()
        row["sport_event_status"]["period_scores"][0]["type"] = "1st_half"
        row["sport_event_status"]["period_scores"][1]["type"] = "2nd_half"
        row["sport_event_status"]["period_scores"].reverse()
        self.assertEqual(sr.normalize(row, DAY, NOW)["halves"], ((14, 14), (16, 14)))

    def test_wrong_sport_day_confirmed_start_and_admin(self):
        mutations = (
            lambda r: r["sport_event"]["sport_event_context"]["sport"].update(id="sr:sport:5"),
            lambda r: r["sport_event"].update(start_time="2026-12-25T14:00:00+00:00"),
            lambda r: r["sport_event"].update(start_time_confirmed=False),
            lambda r: r["sport_event"].update(start_time="2026-12-26T14:00:00"),
            lambda r: r["sport_event"].update(replaced_by="sr:sport_event:999"),
            lambda r: r["sport_event_status"].update(status="ended"),
            lambda r: r["sport_event_status"].update(match_status="overtime"),
            lambda r: r["sport_event_status"].update(decided_by_fed=True),
            lambda r: r["sport_event_status"].update(count_abandoned=True),
            lambda r: r["sport_event_status"].update(home_normaltime_score=25),
            lambda r: r["sport_event_status"].update(home_overtime_score=2),
            lambda r: r["sport_event_status"]["period_scores"][1].update(type="penalties"),
        )
        for mutation in mutations:
            r = sample(); mutation(r)
            with self.subTest(mutation=mutation):
                self.assertIsNone(sr.normalize(r, DAY, NOW))

    def test_bad_score_or_identity(self):
        for key, value in (("home_score", True), ("home_score", "30"), ("away_score", -1),
                           ("away_score", 200), ("winner_id", "sr:competitor:33")):
            row = sample(); row["sport_event_status"][key] = value
            with self.subTest(key=key, value=value):
                self.assertIsNone(sr.normalize(row, DAY, NOW))
        row = sample()
        row["sport_event"]["competitors"][1]["id"] = "sr:competitor:22"
        self.assertIsNone(sr.normalize(row, DAY, NOW))
        row = sample()
        row["sport_event"]["competitors"][1]["qualifier"] = "home"
        self.assertIsNone(sr.normalize(row, DAY, NOW))

    def test_tied_final(self):
        row = sample()
        status = row["sport_event_status"]
        status.update(home_score=28, match_tie=True)
        status.pop("winner_id")
        status["period_scores"][1]["home_score"] = 14
        self.assertIsNotNone(sr.normalize(row, DAY, NOW))
        status["winner_id"] = "sr:competitor:22"
        self.assertIsNone(sr.normalize(row, DAY, NOW))

    def test_stats_not_provider_rows(self):
        row = sample()
        other = sample(); other["sport_event"]["id"] = "sr:sport_event:124"
        other["sport_event_status"].update(status="live")
        result = sr.evaluate(body(row, other), DAY, NOW)
        self.assertEqual(result, {"source_count": 2, "valid_finals": 1, "coherent_halves": 1,
                                  "held": 1, "page_may_be_incomplete": False})
        self.assertNotIn("Fictional", json.dumps(result))
        self.assertNotIn("sr:", json.dumps(result))

    def test_duplicate_event_stops_whole_page(self):
        with self.assertRaisesRegex(sr.Hold, "^duplicate-event$"):
            sr.evaluate(body(sample(), sample()), DAY, NOW)

    def test_schema_empty_and_large(self):
        self.assertEqual(sr.evaluate(body(), DAY, NOW)["source_count"], 0)
        for data in (b'{"summaries": [], "summaries": []}', b'{"summaries":[NaN]}',
                     b'{"summaries":{}}', b'{"results":[]}', b'{}', b'\xff', body({})):
            with self.subTest(data=data), self.assertRaises(sr.Hold):
                sr.evaluate(data, DAY, NOW)
        with patch.object(sr, "LIMIT", 1):
            self.assertTrue(sr.evaluate(body(sample()), DAY, NOW)["page_may_be_incomplete"])
            with self.assertRaises(sr.Hold):
                sr.evaluate(body(sample(), sample()), DAY, NOW)


class TestTransport(unittest.TestCase):
    def reply(self, payload=body(sample())):
        class Reply:
            status = 200
            headers = Message()
            def geturl(self):
                return f"{sr.HOST}/{DAY.isoformat()}/summaries.json?start=0&limit={sr.LIMIT}"
            def read(self, n):
                return payload[:n]
            def __enter__(self):
                return self
            def __exit__(self, *_):
                pass
        Reply.headers["Content-Type"] = "application/json"
        return Reply()

    def test_fixed_trial_header_only(self):
        opener = Mock(); opener.open.return_value = self.reply()
        self.assertEqual(sr.fetch(DAY, "mock-key", opener=opener), body(sample()))
        opener.open.assert_called_once()
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, f"{sr.HOST}/{DAY.isoformat()}/summaries.json?start=0&limit=200")
        self.assertEqual(req.get_header("X-api-key"), "mock-key")
        self.assertNotIn("mock-key", req.full_url)

    def test_statuses_no_repeat(self):
        for code, reason in ((301, "http-error"), (401, "credential-rejected"),
                             (403, "access-refused"), (402, "payment-refused"),
                             (429, "quota-refused"), (500, "http-error")):
            opener = Mock()
            opener.open.side_effect = HTTPError("https://invalid", code, "sensitive mocked body", {}, None)
            with self.subTest(code=code), self.assertRaisesRegex(sr.Hold, "^"+reason+"$"):
                sr.fetch(DAY, "mock-key", opener=opener)
            opener.open.assert_called_once()

    def test_transport(self):
        opener = Mock(); opener.open.side_effect = URLError("private error")
        with self.assertRaisesRegex(sr.Hold, "^transport$"):
            sr.fetch(DAY, "mock-key", opener=opener)
        opener.open.assert_called_once()

    def test_redirect_mismatch_held(self):
        opener = Mock(); reply = self.reply(); reply.geturl = lambda: "https://unrelated.invalid/"
        opener.open.return_value = reply
        with self.assertRaisesRegex(sr.Hold, "^response$"):
            sr.fetch(DAY, "mock-key", opener=opener)
        opener.open.assert_called_once()

    def test_size_and_content_type(self):
        opener = Mock(); opener.open.return_value = self.reply(b"x"*10)
        with patch.object(sr, "MAX_BYTES", 4), self.assertRaisesRegex(sr.Hold, "^response-size$"):
            sr.fetch(DAY, "mock-key", opener=opener)
        reply = self.reply(); reply.headers.replace_header("Content-Type", "text/html")
        opener.open.return_value = reply
        with self.assertRaisesRegex(sr.Hold, "^response$"):
            sr.fetch(DAY, "mock-key", opener=opener)

    def test_real_opener_has_no_redirect_or_proxy(self):
        opener = Mock(); opener.open.return_value = self.reply()
        with patch.object(sr, "build_opener", return_value=opener) as constructor:
            sr.fetch(DAY, "mock-key")
        handlers = constructor.call_args.args
        self.assertEqual(handlers[0].proxies, {})
        self.assertIsNone(handlers[1].redirect_request(None, None, None, None, None, None))


class TestRun(unittest.TestCase):
    def test_claim_before_only_request_and_aggregate_finish(self):
        calls = []
        p = sr.plan(env(), NOW)
        evidence = Mock()
        evidence.reserve.side_effect = lambda *a: (calls.append("reserve") or b"receipt")
        evidence.finish.side_effect = lambda *a: calls.append("finish")
        getter = Mock(side_effect=lambda *a: (calls.append("get") or body(sample())))
        self.assertTrue(sr.run(p, "mock-key", evidence, getter=getter, clock=lambda: NOW))
        self.assertEqual(calls, ["reserve", "get", "finish"])
        getter.assert_called_once()
        self.assertEqual(evidence.finish.call_args.args[2]["valid_finals"], 1)
        self.assertNotIn("Fictional", str(evidence.finish.call_args))

    def test_failed_claim_never_requests(self):
        evidence = Mock(); evidence.reserve.side_effect = sr.Hold("already-claimed")
        getter = Mock()
        with self.assertRaises(sr.Hold):
            sr.run(sr.plan(env(), NOW), "mock-key", evidence, getter=getter, clock=lambda: NOW)
        getter.assert_not_called()
        evidence.finish.assert_not_called()

    def test_no_retry_after_failed_provider(self):
        evidence = Mock(); evidence.reserve.return_value = b"receipt"
        getter = Mock(side_effect=sr.Hold("quota-refused"))
        self.assertFalse(sr.run(sr.plan(env(), NOW), "mock-key", evidence, getter=getter, clock=lambda: NOW))
        getter.assert_called_once()
        evidence.finish.assert_called_once_with(b"receipt", "quota-refused", None, NOW)

    def test_provider_schema_failure_receipt(self):
        evidence = Mock(); evidence.reserve.return_value = b"receipt"
        getter = Mock(return_value=b"not-json")
        self.assertFalse(sr.run(sr.plan(env(), NOW), "mock-key", evidence, getter=getter, clock=lambda: NOW))
        evidence.finish.assert_called_once_with(b"receipt", "schema", None, NOW)

    def test_readback_failure_not_success(self):
        evidence = Mock(); evidence.reserve.return_value = b"receipt"
        evidence.finish.side_effect = sr.Hold("private-readback")
        getter = Mock(return_value=body(sample()))
        with self.assertRaises(sr.Hold):
            sr.run(sr.plan(env(), NOW), "mock-key", evidence, getter=getter, clock=lambda: NOW)
        getter.assert_called_once()

    def test_main_no_gate_never_network_and_no_secret(self):
        with patch.dict(sr.os.environ, {"SRAD": "synthetic-secret"}, clear=True):
            with patch.object(sr, "PrivateEvidence") as archive, patch("sys.stdout", new=io.StringIO()) as out:
                self.assertEqual(sr.main(), 1)
                archive.assert_not_called()
            self.assertNotIn("synthetic-secret", out.getvalue())
            self.assertIn("status=hold", out.getvalue())

    def test_private_path_allowlist(self):
        a = object.__new__(sr.PrivateEvidence)
        a.path = Mock()
        with self.assertRaisesRegex(sr.Hold, "^private-path$"):
            a.safe_path(Path("scores.csv"))
        with self.assertRaisesRegex(sr.Hold, "^private-path$"):
            a.safe_path(Path("research/sportradar-handball/../other.json"))

    def test_reservation_rejects_repeated_pilot(self):
        a = object.__new__(sr.PrivateEvidence)
        a.safe_path = Mock()
        a.safe_path.return_value.exists.return_value = True
        a.append = Mock()
        with self.assertRaisesRegex(sr.Hold, "^already-claimed$"):
            a.reserve(sr.plan(env(), NOW), NOW)
        a.append.assert_not_called()


if __name__ == "__main__":
    unittest.main()
