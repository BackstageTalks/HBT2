"""Is a daily run missing? Reads the runs of daily.yml as JSON and prints 'due', 'resend' or the reason why not.

GitHub starts scheduled workflows hours late and skips many of them. Several clock workflows ask this question often;
whichever comes first after a slot starts the run, so a late or skipped clock is made up by the next one.
"""
from datetime import datetime, time, timedelta, timezone
import json
import sys
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Europe/Bratislava")
# Local time, the same as the jobs in cron-job.org (a minute later there): morning offer, before noon, afternoon, before the evening matches, results at night.
SLOTS = (time(6, 40), time(10, 20), time(13, 20), time(15, 40), time(22, 0))
TRIES = 2       # a red run is repeated once in its slot
RESENDS = 4     # a failed delivery to the web is repeated without a new reading of the sources


def last_slot(now):
    today = now.astimezone(LOCAL).date()
    slots = (datetime.combine(d, t, LOCAL).astimezone(timezone.utc) for d in (today, today - timedelta(days=1)) for t in SLOTS)
    return max(s for s in slots if s <= now)


def decide(runs, now):
    slot = last_slot(now)
    if any(r["status"] != "completed" for r in runs):
        return "running"
    since = [r for r in runs if datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= slot]
    if any(r["conclusion"] == "success" for r in since):
        return f"done since {slot.astimezone(LOCAL):%H:%M}"
    return "due" if len(since) < TRIES else f"failed twice since {slot.astimezone(LOCAL):%H:%M}"


def resend(daily, display):
    """The last finished daily run has no good delivery after it. A skipped one is switched off on purpose."""
    last = next((r for r in daily if r["status"] == "completed"), None)
    after = [r for r in display if last and r["created_at"] > last["created_at"]]
    if not last or any(r["status"] != "completed" or r["conclusion"] in ("success", "skipped") for r in after):
        return False
    return len(after) < RESENDS


if __name__ == "__main__":
    daily, display = (json.load(open(path, encoding="utf-8"))["workflow_runs"] for path in sys.argv[1:3])
    answer = decide(daily, datetime.now(timezone.utc))
    print("resend" if answer not in ("due", "running") and resend(daily, display) else answer)
