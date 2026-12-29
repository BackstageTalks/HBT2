"""Explicit Slovak bookmaker provenance for new handball prices.

The generic Tipsport endpoint is deliberately not treated as Slovakia.
This is a dormant capture/selector rule; it never rewrites issued records.
"""
import os

FLAG = "HBT_SK_ONLY_ENABLED"
LEGACY_NAMES = {"nike-sk": "Niké", "fortuna-sk": "Fortuna"}
BOOKS = {endpoint: name + " SK" for endpoint, name in LEGACY_NAMES.items()}
COUNTRY_FIELDS = ("bookmakerCountry", "bookmaker_country", "marketCountry", "market_country")


def enabled():
    return os.environ.get(FLAG) == "on"


def country_agrees(record):
    """Only explicit bookmaker/market qualifiers count. The league can be anywhere."""
    return isinstance(record, dict) and all(record[k] == "SK" for k in COUNTRY_FIELDS if k in record)


def receipt(endpoint, event):
    """Native regional endpoint is the proof; do not infer country from a league."""
    if not isinstance(endpoint, str) or endpoint not in BOOKS or not country_agrees(event):
        return None
    # One receipt covers the event. Never discard contrary metadata while flattening prices.
    markets = event.get("markets", [])
    if not isinstance(markets, list):
        return None
    for market in markets:
        if not country_agrees(market):
            return None
        selections = market.get("selections")
        if selections is None:
            continue
        if not isinstance(selections, list) or not all(map(country_agrees, selections)):
            return None
    return {"provider": "pulse", "endpoint": endpoint, "market_country": "SK"}


def verified(row):
    if not country_agrees(row):
        return False
    source = row.get("sk_source")
    if not isinstance(source, dict) or set(source) != {"provider", "endpoint", "market_country"}:
        return False
    endpoint = source["endpoint"]
    return (isinstance(endpoint, str) and endpoint in BOOKS
            and source["provider"] == "pulse" and source["market_country"] == "SK"
            and row.get("bookmaker") == BOOKS[endpoint])
