"""Offline, provider-independent accounting. Persist the grant before any GET."""
DAY = 86400
CAP = 50
MONTH_BYTES = 8_000_000_000
MAX_BODY = 16_000_001


def window(headers, now):
    values = []
    for field in ("limit", "remaining", "reset"):
        name = "x-ratelimit-requests-" + field
        entries = headers.get_all(name, []) if hasattr(headers, "get_all") else [headers.get(name)]
        if len(entries) != 1 or not str(entries[0]).isascii() or not str(entries[0]).isdigit():
            raise ValueError("invalid-quota-header")
        values.append(int(entries[0]))
    limit, left, reset = values
    if reset <= DAY:
        reset += now
    if limit != CAP or not 0 <= left < CAP or not now < reset <= now + DAY:
        raise ValueError("invalid-quota-window")
    return dict(reset=reset, left=left)


def active_debit(row, now):
    end = row.get("end", row["at"])
    reset_done = row.get("complete") is True and row.get("verified_window") is True and 0 < row.get("reset",0) <= now and end <= now
    return end > now - DAY and not reset_done


def capacity(history, now, month_start, reserve_bytes=MAX_BODY):
    """Unfinished runs retain their entire grant. Never infer extra credit from reset."""
    rolling = billed = 0
    left = CAP
    for row in sorted(history, key=lambda x: x["at"]):
        count = row["count"]
        if type(count) is not int or not 0 <= count <= CAP or row["at"] > now:
            raise ValueError("invalid-debit")
        end = row.get("end", row["at"])
        # Only a fully reconciled completed grant with a proven header reset
        # can expire before its conservative rolling-day debit.
        reset_done = row.get("complete") is True and row.get("verified_window") is True and 0 < row.get("reset",0) <= now and end <= now
        if active_debit(row,now):
            rolling += count
        if end >= month_start:
            size = row.get("bytes", count * reserve_bytes)
            if type(size) is not int or size < 0:
                raise ValueError("invalid-byte-count")
            billed += size
        if row.get("blocked", 0) > now:
            return 0
        if active_debit(row,now):
            left = max(0, left-count)
        if row.get("reset", 0) > now:
            left = min(left, row["left"])
        elif reset_done:
            # Never erase another still-unexpired reservation from rolling.
            left = min(left, CAP-rolling)
    return max(0, min(CAP-rolling, left, (MONTH_BYTES-billed)//reserve_bytes))
