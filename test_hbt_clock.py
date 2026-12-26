from datetime import datetime, timezone
import unittest

from hbt_clock import LOCAL, decide, last_slot, resend


def at(hour, minute=0, day=26):
    return datetime(2026, 12, day, hour, minute, tzinfo=LOCAL)


def run(when, conclusion="success", status="completed"):
    return {"created_at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "conclusion": conclusion, "status": status}


class Clock(unittest.TestCase):
    def test_slot_before_the_first_of_the_day_is_last_night(self):
        self.assertEqual(last_slot(at(3)), at(22, day=25))
        self.assertEqual(last_slot(at(6, 40)), at(6, 40))

    def test_summer_time_keeps_the_local_hour(self):
        self.assertEqual(last_slot(datetime(2027, 7, 1, 5, 0, tzinfo=timezone.utc)), datetime(2027, 7, 1, 4, 40, tzinfo=timezone.utc))
        self.assertEqual(last_slot(datetime(2026, 12, 26, 5, 41, tzinfo=timezone.utc)), at(6, 40))

    def test_one_good_run_per_slot_however_late(self):
        night = run(at(23, day=25))
        self.assertTrue(decide([night], at(3)).startswith("done"))
        self.assertEqual(decide([night], at(9, 30)), "due")
        self.assertTrue(decide([run(at(9, 31)), night], at(10)).startswith("done"))
        self.assertEqual(decide([run(at(9, 31)), night], at(10, 25)), "due")

    def test_no_second_run_beside_a_running_one(self):
        self.assertEqual(decide([run(at(7), None, "in_progress")], at(10, 30)), "running")

    def test_a_red_run_is_repeated_once(self):
        self.assertEqual(decide([run(at(7), "failure")], at(8)), "due")
        self.assertTrue(decide([run(at(7), "failure"), run(at(8), "failure")], at(9)).startswith("failed"))
        self.assertEqual(decide([run(at(7), "failure"), run(at(8), "failure")], at(10, 20)), "due")

    def test_failed_delivery_is_repeated_a_few_times(self):
        daily, old = [run(at(7))], run(at(6))
        bad, good, gone, off = (run(at(7, 5), c) for c in ("failure", "success", "cancelled", "skipped"))
        sent = lambda *display: resend(daily, display)
        self.assertEqual([sent(), sent(old), sent(bad, old), sent(gone), sent(bad, bad, bad)], [True] * 5)
        self.assertEqual([sent(good, bad), sent(off), sent(*[bad] * 4), sent(run(at(7, 6), None, "in_progress"), bad)], [False] * 4)
        self.assertFalse(resend([], []))

    def test_no_history(self):
        self.assertEqual(decide([], at(12)), "due")


if __name__ == "__main__":
    unittest.main()
