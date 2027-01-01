"""Read-only, separately gated correction-specific period evidence.

The ordinary period-enrichment block for all corrected IDs remains intact.
The only permitted private manifest is exactly the reviewed digest below.
No source, result, provider call or model logic lives here.
"""
import hashlib
import json
import re
import warnings
from datetime import datetime, timedelta

PINNED_MANIFEST_SHA256 = "cf2c9db2e4249d66b889d0ddca69762f88071be59209b3c9cd6431ecb19607c6"
MANIFEST_NAME = "corrected-periods.json"
FIELDS = {"id","file","league","start_utc","home_id","away_id","raw_score","score",
          "old_first","old_second","first","second","protocol_url","protocol_sha256",
          "protocol_match_number","raw_blob","correction_blob","source_state_sha"}
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
ID = re.compile(r"[1-9][0-9]{0,20}\Z")

def _unique_pairs(pairs):
    out={}
    for k,v in pairs:
        if k in out: raise ValueError("duplicate key")
        out[k]=v
    return out

def _pair(s):
    if not isinstance(s,str) or not re.fullmatch(r"(?:0|[1-9][0-9]?)-(?:0|[1-9][0-9]?)",s):
        return None
    return tuple(map(int,s.split("-")))

def _valid_item(item):
    if not isinstance(item,dict) or set(item)!=FIELDS or not all(isinstance(v,str) for v in item.values()):
        return False
    if not all(ID.fullmatch(item[k]) for k in ("id","home_id","away_id","protocol_match_number")) or item["home_id"]==item["away_id"]:
        return False
    if not re.fullmatch(r"[a-z0-9-]+",item["league"]) or not re.fullmatch(r"[a-z0-9-]+-20[0-9]{2}\.csv",item["file"]) or not item["file"].startswith(item["league"]+"-"):
        return False
    if not all(HEX40.fullmatch(item[k]) for k in ("raw_blob","correction_blob","source_state_sha")) or not HEX64.fullmatch(item["protocol_sha256"]):
        return False
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9/_\-.]+\.pdf",item["protocol_url"]):
        return False
    if item["old_first"]!="" or item["old_second"]!="":
        return False
    try:
        start=datetime.fromisoformat(item["start_utc"].replace("Z","+00:00"))
        if start.utcoffset()!=timedelta(0): return False
    except (ValueError,TypeError,OverflowError):return False
    raw,ft,first,second=(_pair(item[k]) for k in ("raw_score","score","first","second"))
    return bool(raw and ft and first and second and raw!=ft and sum(ft)>=30 and sum(first)>0 and sum(second)>0
                and tuple(a+b for a,b in zip(first,second))==ft)

def parse_verified(raw, expected_sha=PINNED_MANIFEST_SHA256):
    """Fail closed: exactly one digest-pinned, structural and arithmetic-valid record."""
    if not isinstance(raw,bytes) or len(raw)>10000 or hashlib.sha256(raw).hexdigest()!=expected_sha:
        raise ValueError("unapproved manifest")
    data=json.loads(raw,object_pairs_hook=_unique_pairs)
    if not isinstance(data,dict) or set(data)!={"schema","records"} or type(data["schema"]) is not int or data["schema"]!=1:
        raise ValueError("invalid manifest")
    records=data["records"]
    if not isinstance(records,list) or len(records)!=1 or not _valid_item(records[0]):
        raise ValueError("invalid evidence")
    return {records[0]["id"]:records[0]}

def load_verified(folder, enabled=False):
    """Absent/OFF is no-op; an absent or altered private manifest is withheld."""
    if enabled is not True:
        return {}
    try:
        path=folder/MANIFEST_NAME
        if not path.is_file() or path.is_symlink() or path.stat().st_size>10000:
            raise ValueError("missing evidence")
        return parse_verified(path.read_bytes())
    except (OSError,ValueError,TypeError):
        warnings.warn("Corrected period evidence withheld",RuntimeWarning)
        return {}

def enrich_corrected(raw_rows, corrected_rows, filename, league, fixes, verified, now, duplicates=()):
    """Fill exactly the two blank halves of the pinned correction, in memory only.

    Match current raw and corrected views, ordered IDs, UTC, status, FT and
    existing separately approved correction proof. Never touch another row,
    change FT, overwrite periods, or relax the generic correction block.
    """
    out=dict(corrected_rows)
    if len(verified)!=1:
        return out
    for event_id,item in verified.items():
        raw=raw_rows.get(event_id); fixed=corrected_rows.get(event_id); fix=fixes.get(event_id)
        if event_id in duplicates or not all(isinstance(x,dict) for x in (raw,fixed,fix)):
            continue
        if not _valid_item(item) or item["id"]!=event_id or item["file"]!=filename or item["league"]!=league:
            continue
        if fix.get("league")!=league or fix.get("start_utc")!=item["start_utc"] or fix.get("was")!=item["raw_score"] or fix.get("score")!=item["score"]:
            continue
        proof=fix.get("proof")
        if not isinstance(proof,list) or item["protocol_url"] not in proof:
            continue
        expected={"id":event_id,"start_utc":item["start_utc"],"home_id":item["home_id"],"away_id":item["away_id"],
                  "status":"Finished","first":"","second":""}
        if any(raw.get(k)!=v or fixed.get(k)!=v for k,v in expected.items()):
            continue
        if raw.get("score")!=item["raw_score"] or fixed.get("score")!=item["score"]:
            continue
        try:
            start=datetime.fromisoformat(item["start_utc"].replace("Z","+00:00"))
            if now.utcoffset() is None or start>now: continue
        except (AttributeError,TypeError,ValueError,OverflowError):continue
        # The input dictionaries are immutable from our perspective; no writes.
        out[event_id]=dict(fixed,first=item["first"],second=item["second"])
    return out
