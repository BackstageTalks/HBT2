"""Explicit Slovak bookmaker provenance for new handball prices.

The generic Tipsport endpoint is deliberately not treated as Slovakia.
This is a dormant capture/selector rule; it never rewrites issued records.
"""
import os

FLAG = "HBT_SK_ONLY_ENABLED"
BOOKS = {"nike-sk": "Niké SK", "fortuna-sk": "Fortuna SK"}

def enabled():
    return os.environ.get(FLAG) == "on"

def receipt(endpoint, event):
    """Native regional endpoint is the proof; do not infer country from a league."""
    if endpoint not in BOOKS or not isinstance(event, dict):
        return None
    # Provider-supplied explicit bookmaker market qualifiers must agree.
    for field in ("bookmakerCountry", "bookmaker_country", "marketCountry", "market_country"):
        if field in event and event[field] != "SK":
            return None
    return {"provider": "pulse", "endpoint": endpoint, "market_country": "SK"}

def verified(row):
    if not isinstance(row, dict):
        return False
    source = row.get("sk_source")
    if not isinstance(source, dict) or set(source) != {"provider", "endpoint", "market_country"}:
        return False
    endpoint = source["endpoint"]
    return (isinstance(endpoint, str) and endpoint in BOOKS
            and source["provider"] == "pulse" and source["market_country"] == "SK"
            and row.get("bookmaker") == BOOKS[endpoint])
