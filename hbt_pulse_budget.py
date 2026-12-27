"""One HBT-only local cap accounts for ordinary usage AND durable research claims.

The ordinary usage counter is unchanged. Research claims are independent,
immutable evidence in the same private state branch and concurrency group. A
failed physical call, or a crash after a claim, still consumes one reservation.
"""
from datetime import datetime
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

DAILY_CAP = 160
MAX_RESEARCH_PAGES = 3
RESEARCH_BOOKS = {"tipsport", "doxxbet-sk", "winamax"}
MAX_RESEARCH_DAILY = len(RESEARCH_BOOKS) * MAX_RESEARCH_PAGES
ROOT = Path("research/pulse-handball")
LOCAL = ZoneInfo("Europe/Bratislava")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
FILENAME = re.compile(r"(tipsport|doxxbet-sk|winamax)-([1-3])(-retest)?\.json\Z")
FIELDS = {"day", "bookmaker", "page", "scope", "workflow_run_id", "workflow_attempt", "reserved_utc"}


def require(condition):
    if not condition:
        raise ValueError("invalid HBT research receipt")


def unique_pairs(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data)
        data[key] = value
    return data


def research_receipts(state, day):
    """Validated immutable attempts keyed by filename; missing tree is empty."""
    require(isinstance(day, str) and DATE.fullmatch(day))
    datetime.fromisoformat(day)
    path = Path(state)
    require(path.is_dir() and not path.is_symlink())
    for part in (*ROOT.parts, "receipts", day):
        path = path / part
        require(not path.is_symlink())
        if not path.exists():
            return {}
        require(path.is_dir())
    entries = list(path.iterdir())
    require(len(entries) <= MAX_RESEARCH_DAILY)
    receipts = {}
    for receipt in entries:
        match = FILENAME.fullmatch(receipt.name)
        require(match and receipt.is_file() and not receipt.is_symlink() and 0 < receipt.stat().st_size <= 4096)
        data = json.loads(receipt.read_bytes(), object_pairs_hook=unique_pairs)
        require(isinstance(data, dict) and set(data) == FIELDS and data["day"] == day and data["scope"] == "handball")
        book, page, retest = match.groups()
        require(not retest or page == "1")
        require(data["bookmaker"] == book and type(data["page"]) is int and data["page"] == int(page))
        for field, bound in (("workflow_run_id", 20), ("workflow_attempt", 4)):
            value = data[field]
            require(isinstance(value, str) and re.fullmatch(r"[0-9]{1," + str(bound) + r"}", value))
        stamp = data["reserved_utc"]
        require(isinstance(stamp, str) and len(stamp) <= 64)
        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        require(at.utcoffset() is not None and at.astimezone(LOCAL).date().isoformat() == day)
        receipts[receipt.name] = data
    # Retest is limited to one distinct same-day first-page attempt with its
    # original immutable claim. No normal session can follow a retest.
    retests = [name for name in receipts if name.endswith("-retest.json")]
    if retests:
        require(len(retests) == 1 and len(receipts) == 2)
        retry = retests[0]
        original = retry.replace("-retest.json", ".json")
        require(original in receipts)
        require(receipts[original]["workflow_run_id"] != receipts[retry]["workflow_run_id"])
        require(datetime.fromisoformat(receipts[original]["reserved_utc"].replace("Z", "+00:00")) <=
                datetime.fromisoformat(receipts[retry]["reserved_utc"].replace("Z", "+00:00")))
    return receipts


def research_reserved(state, day):
    """Count attempts, not successful pages. Both claims are charged."""
    return len(research_receipts(state, day))


def room(ordinary, research, proposed):
    """No negative or unknown counts; reserve both same-key scopes together."""
    return (type(ordinary) is int and 0 <= ordinary <= DAILY_CAP and
            type(research) is int and 0 <= research <= MAX_RESEARCH_DAILY and
            type(proposed) is int and proposed >= 0 and ordinary + research + proposed <= DAILY_CAP)
