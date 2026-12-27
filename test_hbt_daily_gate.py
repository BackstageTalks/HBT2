"""Offline contract tests for daily activation (no workflow dispatch)."""
from pathlib import Path
import re
import unittest


BASE = Path(__file__).resolve().parent
EXPECTED = (
    "github.repository == 'BackstageTalks/HBT2'",
    "github.ref == 'refs/heads/main'",
    "vars.SPORT_SPLIT_ENABLED == 'on'",
    "vars.HBT_DAILY == 'on'",
)


def job_gate(source, job):
    match = re.search(
        rf"(?m)^  {job}:\s*\n    if: (.+)$", source
    )
    if match is None:
        raise AssertionError(f"Missing job-level if for {job}")
    return tuple(part.strip() for part in match.group(1).split("&&"))


def evaluates(clauses, values):
    """Model the exact string-comparison subset of the GitHub expression.

    GitHub expression strings compare case-insensitively; an unset variable
    is the empty string. Reject unsupported clauses rather than guessing.
    """
    for clause in clauses:
        match = re.fullmatch(r"([\w.]+) (==|!=) '([^']*)'", clause)
        if not match:
            raise AssertionError(clause)
        key, op, rhs = match.groups()
        equal = values.get(key, "").casefold() == rhs.casefold()
        if equal != (op == "=="):
            return False
    return True


class DailyGate(unittest.TestCase):
    def workflows(self):
        for job in ("daily", "clock"):
            source = (BASE / ".github" / "workflows" / f"{job}.yml").read_text()
            yield job, job_gate(source, job)

    def test_exact_guard(self):
        for job, clauses in self.workflows():
            with self.subTest(job=job):
                self.assertEqual(clauses, EXPECTED)

    def test_unset_off_unknown_and_on(self):
        base = {
            "github.repository": "BackstageTalks/HBT2",
            "github.ref": "refs/heads/main",
            "vars.SPORT_SPLIT_ENABLED": "on",
        }
        for job, clauses in self.workflows():
            for value, expected in ((None, False), ("", False), ("off", False),
                                    ("enabled", False), ("true", False),
                                    ("on ", False), ("on", True), ("ON", True)):
                with self.subTest(job=job, daily=value):
                    inputs = dict(base)
                    if value is not None:
                        inputs["vars.HBT_DAILY"] = value
                    self.assertEqual(evaluates(clauses, inputs), expected)

    def test_wrong_repository_ref_or_split_stops_even_daily_on(self):
        base = {
            "github.repository": "BackstageTalks/HBT2",
            "github.ref": "refs/heads/main",
            "vars.SPORT_SPLIT_ENABLED": "on",
            "vars.HBT_DAILY": "on",
        }
        for job, clauses in self.workflows():
            for key, value in (("github.repository", "Other/Fork"),
                               ("github.ref", "refs/heads/other"),
                               ("vars.SPORT_SPLIT_ENABLED", ""),
                               ("vars.SPORT_SPLIT_ENABLED", "off")):
                with self.subTest(job=job, key=key, value=value):
                    self.assertFalse(evaluates(clauses, dict(base, **{key: value})))


if __name__ == "__main__":
    unittest.main()
