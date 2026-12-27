"""Synthetic, fully offline checks for bounded handball research."""
import copy
from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hbt_ash as ash
import hbt_ash_state as state
from sport_state import git

NOW = datetime(2030, 3, 10, 12, 0, tzinfo=timezone.utc)
DAY = "2030-03-08"


def env(**kwargs):
    value = {"GITHUB_REPOSITORY": "BackstageTalks/HBT2", "GITHUB_REF": "refs/heads/main",
             "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
             "GITHUB_RUN_ID": "123", "HBT_ASH_MODE": "harvest",
             "HBT_ASH_FROM": DAY, "HBT_ASH_TO": "2030-03-09",
             "HBT_ASH_FREE_CONFIRMED": "true"}
    value.update(kwargs)
    return value


def account(free=100):
    return {"success": True, "account": {"status": "active", "unlimited": False},
            "credits": {"total": free, "free": free, "plan": 0, "payg": 0,
                        "free_resets_at": (NOW + timedelta(days=20)).isoformat()},
            "plan": None, "spend": {"today": 20, "this_month": 50,
                                    "daily_limit": 30, "monthly_limit": 100, "period": "UTC"},
            "key": {"id": "test-not-used"}}


def events(day=DAY, halves=True, sport="handball"):
    row = {"id": 12345, "sport": sport, "start_time": day + "T10:00:00Z",
           "status": "finished", "home_score": 30, "away_score": 24,
           "home_team": {"id": 10, "name": "Synthetic Home"},
           "away_team": {"id": 20, "name": "Synthetic Away"},
           "tournament": {"id": 99}, "category": {"id": 77}}
    if halves:
        row["raw"] = {"homeScore": {"period1": 15, "period2": 15},
                      "awayScore": {"period1": 12, "period2": 12}}
    return {"date": day, "utc_offset": 0, "tournament_id": None, "category_id": None,
            "count": 1, "events": [row], "cached": False, "credits_used": 1}


def response(day, remaining=99, halves=True):
    return events(day, halves), {"x-credits-used": "1", "x-credits-remaining": str(remaining),
                                 "x-request-id": "12345678-4321-4321-4321-123456789abc"}


class SpecTest(unittest.TestCase):
    def test_exact_past_range(self):
        spec = ash.spec_from_env(env(), NOW)
        self.assertEqual(spec.days, (DAY, "2030-03-09"))
        self.assertEqual(spec.params(DAY), {"date": DAY, "utc_offset": "0", "raw": "1", "sport": "handball", "top": "20"})
        self.assertEqual(str(spec.path(DAY, "claim.json")), "research/api-sh-handball/top20/" + DAY + ".claim.json")

    def test_proof_mode_no_queries(self):
        spec = ash.spec_from_env(env(HBT_ASH_MODE="proof", HBT_ASH_FROM="", HBT_ASH_TO="",
                                     HBT_ASH_FREE_CONFIRMED="false"), NOW)
        self.assertEqual(spec.days, ())
        with self.assertRaises(ash.Hold):
            ash.spec_from_env(env(HBT_ASH_MODE="proof"), NOW)

    def test_bad_runtime(self):
        for bad in [{"GITHUB_REPOSITORY": "BackstageTalks/HBT"},
                    {"GITHUB_EVENT_NAME": "pull_request"}, {"GITHUB_REF": "refs/heads/other"},
                    {"GITHUB_RUN_ATTEMPT": "2"}, {"GITHUB_RUN_ID": "x"}]:
            with self.subTest(bad=bad), self.assertRaises(ash.Hold):
                ash.spec_from_env(env(**bad), NOW)

    def test_no_owner_attestation(self):
        with self.assertRaises(ash.Hold):
            ash.spec_from_env(env(HBT_ASH_FREE_CONFIRMED="false"), NOW)

    def test_bad_dates_scope_and_bound(self):
        for bad in [{"HBT_ASH_FROM": "2030-03-05"}, {"HBT_ASH_FROM": "2030-03-09", "HBT_ASH_TO": DAY},
                    {"HBT_ASH_TO": "2030-03-10"}, {"HBT_ASH_FROM": "2030-02-31"},
                    {"HBT_ASH_FROM": "2030-3-8"}, {"HBT_ASH_CATEGORY": "../unsafe"},
                    {"HBT_ASH_CATEGORY": "12", "HBT_ASH_TOURNAMENT": "34"}]:
            with self.subTest(bad=bad), self.assertRaises(ash.Hold):
                ash.spec_from_env(env(**bad), NOW)

    def test_category_scope(self):
        spec = ash.spec_from_env(env(HBT_ASH_CATEGORY="77"), NOW)
        self.assertEqual(spec.key, "category-77")
        self.assertEqual(spec.params(DAY), {"date": DAY, "utc_offset": "0", "raw": "1", "category_id": "77"})


    def test_tournament_scope(self):
        spec = ash.spec_from_env(env(HBT_ASH_TOURNAMENT="99"), NOW)
        self.assertEqual(spec.key, "tournament-99")
        self.assertEqual(spec.params(DAY), {"date": DAY, "utc_offset": "0", "raw": "1", "tournament_id": "99"})


class ProofTest(unittest.TestCase):
    def test_exact_schema(self):
        self.assertEqual(ash.free_proof(account(), NOW, 3), ash.Proof(100, 10, 50))

    def test_fail_closed_paid_or_unknown(self):
        changes = [
            ("credits", "plan", 1), ("credits", "payg", 1),
            ("credits", "total", 101), ("credits", "free", "100"),
            ("credits", "free_resets_at", NOW.isoformat()),
            ("account", "status", "disabled"), ("account", "unlimited", True),
            ("spend", "daily_limit", None), ("spend", "monthly_limit", None),
            ("spend", "monthly_limit", 1001), ("spend", "daily_limit", 20),
            ("spend", "period", "local"), ("spend", "today", True),
        ]
        for outer, key, value in changes:
            row = account()
            row[outer][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ash.Hold):
                ash.free_proof(row, NOW, 3)
        row = account()
        row["plan"] = {"id": "synthetic"}
        with self.assertRaises(ash.Hold):
            ash.free_proof(row, NOW, 1)
        with self.assertRaises(ash.Hold):
            ash.free_proof({"credits": {"total": 999}}, NOW, 1)

    def test_missing_or_charged_proof(self):
        with self.assertRaises(ash.Hold):
            ash.account(lambda _: (account(), {"x-credits-used": "1"}), NOW, 1)
        with self.assertRaises(ash.Hold):
            ash.account(lambda _: (account(), {"x-credits-used": "abc"}), NOW, 1)


class ResponseTest(unittest.TestCase):
    def setUp(self):
        self.spec = ash.spec_from_env(env(), NOW)
        self.proof = ash.free_proof(account(), NOW, 3)

    def test_valid(self):
        self.assertEqual(ash.validate_response(*response(DAY), self.spec, DAY, self.proof)[1:], (1, 1, 1))

    def test_no_raw_or_bad_halves_is_not_invented(self):
        self.assertEqual(ash.validate_response(*response(DAY, halves=False), self.spec, DAY, self.proof)[1:], (1, 1, 0))
        b, h = response(DAY)
        b["events"][0]["raw"]["homeScore"]["period1"] = 16
        self.assertEqual(ash.validate_response(b, h, self.spec, DAY, self.proof)[1:], (1, 1, 0))

    def test_wrong_date_sport_charge_duplicate(self):
        for field, value in [("date", "2030-03-01"), ("utc_offset", 3600),
                             ("count", 2), ("credits_used", 0), ("success", False)]:
            b, h = response(DAY)
            b[field] = value
            with self.subTest(field=field), self.assertRaises(ash.Hold):
                ash.validate_response(b, h, self.spec, DAY, self.proof)
        for field in ("x-credits-remaining", "x-credits-used", "x-request-id"):
            b, h = response(DAY)
            del h[field]
            with self.subTest(header=field), self.assertRaises(ash.Hold):
                ash.validate_response(b, h, self.spec, DAY, self.proof)
        for remaining in (98, 100):
            with self.assertRaises(ash.Hold):
                ash.validate_response(*response(DAY, remaining), self.spec, DAY, self.proof)
        b, h = response(DAY)
        b["events"][0]["sport"] = "tennis"
        with self.assertRaises(ash.Hold):
            ash.validate_response(b, h, self.spec, DAY, self.proof)
        b, h = response(DAY)
        b["events"].append(copy.deepcopy(b["events"][0]))
        b["count"] = 2
        with self.assertRaises(ash.Hold):
            ash.validate_response(b, h, self.spec, DAY, self.proof)

    def test_category_identity(self):
        spec = ash.spec_from_env(env(HBT_ASH_CATEGORY="77"), NOW)
        b, h = response(DAY)
        b["category_id"] = 77
        ash.validate_response(b, h, spec, DAY, self.proof)
        b["events"][0]["category"]["id"] = 66
        with self.assertRaises(ash.Hold):
            ash.validate_response(b, h, spec, DAY, self.proof)


class LocalRepoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.spec = ash.spec_from_env(env(), NOW)
        git(self.root, "init", "-q")
        git(self.root, "config", "user.name", "Synthetic")
        git(self.root, "config", "user.email", "")
        (self.root / "sentinel.txt").write_text("unchanged")
        git(self.root, "add", "sentinel.txt")
        git(self.root, "commit", "-qm", "Synthetic baseline")
        self.old = git(self.root, "hash-object", "sentinel.txt")

    def claims(self, commit=True):
        for day in self.spec.days:
            ash.write_once(self.root, self.spec.path(day, "claim.json"),
                           ash.json_bytes(ash.claim_body(self.spec, day)))
        if commit:
            git(self.root, "add", "--", str(ash.ARCHIVE))
            git(self.root, "commit", "-qm", "Synthetic reservations")

    def test_collect_sequential_and_readback(self):
        self.claims()
        calls = []
        def get(path, params=None):
            calls.append(path)
            if path == ash.ACCOUNT:
                body = account(100 if len(calls) == 1 else 99)
                if len(calls) > 1:
                    body["spend"]["today"] += 1
                    body["spend"]["this_month"] += 1
                return body, {}
            return response(params["date"], 99 if len(calls) == 2 else 98)
        result = ash.collect(self.root, self.spec, get, clock=lambda: NOW)
        self.assertEqual(result, (0, 2, 2, 2, 2))
        self.assertEqual(calls, [ash.ACCOUNT, ash.MATCHES, ash.ACCOUNT, ash.MATCHES])
        self.assertEqual(git(self.root, "hash-object", "sentinel.txt"), self.old)
        paths = {str(self.spec.path(d, s)) for d in self.spec.days for s in ("json.gz", "receipt.json")}
        self.assertEqual(state.status_paths(self.root), paths)
        with patch.object(state, "commit_new") as save:
            state.save(self.root, "unused", "unused", self.spec)
            self.assertEqual({str(x) for x in save.call_args.args[3]}, paths)
        with self.assertRaises(ash.Hold):
            ash.collect(self.root, self.spec, get, clock=lambda: NOW)

    def test_between_days_balance_changes_stop(self):
        self.claims()
        calls = []
        def get(path, params=None):
            calls.append(path)
            if path == ash.ACCOUNT:
                return account(), {}
            return response(params["date"])
        self.assertEqual(ash.collect(self.root, self.spec, get, clock=lambda: NOW), (2, 1, 1, 1, 1))
        self.assertEqual(calls, [ash.ACCOUNT, ash.MATCHES, ash.ACCOUNT])
        receipt = json.loads((self.root / self.spec.path(self.spec.days[1], "receipt.json")).read_text())
        self.assertEqual(receipt["reason"], "account-balance-changed")
        self.assertFalse(receipt["attempted"])

    def test_first_error_stops(self):
        self.claims()
        calls = []
        def get(path, params=None):
            calls.append(path)
            if path == ash.ACCOUNT:
                return account(), {}
            raise ash.Hold("synthetic-error")
        self.assertEqual(ash.collect(self.root, self.spec, get, clock=lambda: NOW), (2, 1, 0, 0, 0))
        self.assertEqual(calls, [ash.ACCOUNT, ash.MATCHES])
        self.assertFalse((self.root / self.spec.path(self.spec.days[1], "receipt.json")).exists())
        with patch.object(state, "commit_new") as save:
            state.save(self.root, "unused", "unused", self.spec)
            self.assertEqual(save.call_args.args[3], [self.spec.path(DAY, "receipt.json")])

    def test_unknown_remaining_and_empty_result_stop(self):
        self.claims()
        calls = []
        def get(path, params=None):
            calls.append(path)
            if path == ash.ACCOUNT:
                return account(), {}
            return response(params["date"], halves=False)
        self.assertEqual(ash.collect(self.root, self.spec, get, clock=lambda: NOW), (2, 1, 1, 1, 0))
        self.assertEqual(calls, [ash.ACCOUNT, ash.MATCHES])
        with patch.object(state, "commit_new") as save:
            state.save(self.root, "unused", "unused", self.spec)
            self.assertEqual(set(save.call_args.args[3]), {self.spec.path(DAY, "receipt.json"), self.spec.path(DAY, "json.gz")})

    def test_uncommitted_reservation_never_calls(self):
        self.claims(commit=False)
        with patch.object(ash, "git", side_effect=ash.Hold("synthetic-untracked")):
            with self.assertRaises(ash.Hold):
                ash.collect(self.root, self.spec, lambda *args: self.fail("provider call"), clock=lambda: NOW)

    def test_account_hold_before_call(self):
        self.claims()
        calls = []
        def get(path):
            calls.append(path)
            return account(1), {}
        self.assertEqual(ash.collect(self.root, self.spec, get, clock=lambda: NOW), (2, 0, 0, 0, 0))
        self.assertEqual(calls, [ash.ACCOUNT])

    def test_reserve_and_duplicate_refusal(self):
        with patch.object(state, "commit_new") as commit:
            state.reserve(self.root, "unused", "unused", self.spec)
            self.assertEqual(set(commit.call_args.args[3]), {self.spec.path(d,"claim.json") for d in self.spec.days})
        with self.assertRaises(ash.Hold):
            state.reserve(self.root, "unused", "unused", self.spec)

    def test_commit_refuses_unrelated_or_modified_files(self):
        (self.root / "sentinel.txt").write_text("changed")
        with self.assertRaises(ash.Hold):
            state.commit_new(self.root, "unused", "unused", [], "synthetic")
        git(self.root, "checkout", "--", "sentinel.txt")
        (self.root / "unrelated.txt").write_text("unexpected")
        with self.assertRaises(ash.Hold):
            state.commit_new(self.root, "unused", "unused", [], "synthetic")

    def test_exact_append_and_readback_transport(self):
        git(self.root, "branch", "-M", "hbt-state")
        git(self.root, "remote", "add", "origin", "https://github.com/BackstageTalks/hbt.git")
        relative = self.spec.path(DAY, "claim.json")
        ash.write_once(self.root, relative, ash.json_bytes(ash.claim_body(self.spec, DAY)))
        initial = git(self.root, "rev-parse", "HEAD").decode().strip()
        seen = []
        def fake_git(root, *args, authenticated=False):
            if args[0] == "push":
                self.assertEqual(args, ("push", "-q", "origin", "HEAD:refs/heads/hbt-state"))
                self.assertTrue(authenticated)
                seen.append(git(root, "rev-parse", "HEAD").decode().strip())
                return b""
            return git(root, *args, authenticated=False)
        with patch.object(state, "git", side_effect=fake_git), patch.object(
            state, "remote_sha", side_effect=lambda *a: seen[-1] if seen else initial):
            state.commit_new(self.root, "BackstageTalks/hbt", "unused", [relative], "Synthetic exact append")
        self.assertEqual(len(seen), 1)
        self.assertEqual(state.status_paths(self.root), set())
        self.assertEqual(git(self.root, "diff", "--name-only", initial, "HEAD").decode().splitlines(), [str(relative)])

    def test_symlink_rejected(self):
        target = self.root / "research"
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ash.Hold):
            ash.write_once(self.root, self.spec.path(DAY, "claim.json"), b"bad")


if __name__ == "__main__":
    unittest.main()
