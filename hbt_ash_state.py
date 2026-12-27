"""Private archive-only state transport for HBT API.SH research."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from sport_state import api, credentials, git, verify_private, BRANCH
from hbt_ash import (Hold, STATE, ARCHIVE, MAX_BYTES, Spec, claim_body,
                     file_path, json_bytes, now_utc, spec_from_env, uint,
                     verify_claim, write_once)

DATA_REPO = "BackstageTalks/hbt"


def private_credentials():
    repo, token = credentials()
    if repo != DATA_REPO:
        raise Hold("wrong-private-repo")
    verify_private(repo, token)
    return repo, token


def remote_sha(repo, token):
    sha = api("repos/" + repo + "/git/ref/heads/" + BRANCH, token)["object"]["sha"]
    if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise Hold("invalid-state-revision")
    return sha


def ensure_checkout(repo, token):
    path = STATE
    if path.exists() or path.is_symlink():
        raise Hold("state-dir-exists")
    expected = remote_sha(repo, token)
    path.mkdir()
    git(path, "init", "-q")
    git(path, "remote", "add", "origin", f"https://github.com/{repo}.git")
    git(path, "fetch", "--depth=1", "--no-tags", "origin", f"refs/heads/{BRANCH}", authenticated=True)
    if git(path, "rev-parse", "FETCH_HEAD").decode().strip() != expected:
        raise Hold("state-advanced")
    git(path, "checkout", "-q", "-b", BRANCH, "FETCH_HEAD")
    if git(path, "status", "--porcelain", "--untracked-files=all"):
        raise Hold("dirty-state-checkout")


def status_paths(root):
    # Only new files, never an edited/removed file or a staged change.
    entries = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").split(b"\0")
    out = set()
    for entry in entries:
        if not entry:
            continue
        if not entry.startswith(b"?? "):
            raise Hold("unexpected-state-edit")
        try:
            path = entry[3:].decode("utf-8")
        except UnicodeError:
            raise Hold("unexpected-state-edit") from None
        out.add(path)
    return out


def commit_new(root, repo, token, paths, message):
    expected = {str(p) for p in paths}
    if any(not re.fullmatch(r"research/api-sh-handball/(?:top20|(?:category|tournament)-[1-9][0-9]{0,9})/\d{4}-\d{2}-\d{2}\.(?:claim\.json|receipt\.json|json\.gz)", x) for x in expected):
        raise Hold("unexpected-state-path")
    observed = status_paths(root)
    if observed != expected:
        raise Hold("unexpected-state-files")
    if not expected:
        return
    if (git(root, "remote", "get-url", "origin").decode().strip() != f"https://github.com/{repo}.git" or
        git(root, "branch", "--show-current").decode().strip() != BRANCH):
        raise Hold("wrong-state-checkout")
    parent = git(root, "rev-parse", "HEAD").decode().strip()
    if not re.fullmatch(r"[a-f0-9]{40}", parent) or remote_sha(repo, token) != parent:
        raise Hold("state-advanced")
    git(root, "add", "--", *sorted(expected))
    staged = git(root, "diff", "--cached", "--name-status", "-z").split(b"\0")
    if staged[-1:] != [b""]:
        raise Hold("invalid-staged-result")
    staged = staged[:-1]
    if len(staged) != 2 * len(expected) or any(x != b"A" for x in staged[::2]) or {p.decode() for p in staged[1::2]} != expected:
        raise Hold("unexpected-staged-files")
    git(root, "config", "user.name", "BlinQ")
    git(root, "config", "user.email", "")
    git(root, "commit", "-qm", message)
    rev = git(root, "rev-parse", "HEAD").decode().strip()
    git(root, "push", "-q", "origin", "HEAD:refs/heads/" + BRANCH, authenticated=True)
    if remote_sha(repo, token) != rev:
        raise Hold("private-readback-mismatch")


def reserve(root, repo, token, spec):
    if spec.mode != "harvest" or not spec.attested:
        raise Hold("owner-free-attestation-required")
    if status_paths(root):
        raise Hold("dirty-state-checkout")
    for day in spec.days:
        if any(file_path(root, spec.path(day, suffix)).exists()
               for suffix in ("claim.json", "receipt.json", "json.gz")):
            raise Hold("already-reserved")
    paths = []
    for day in spec.days:
        relative = spec.path(day, "claim.json")
        write_once(root, relative, json_bytes(claim_body(spec, day)))
        paths.append(relative)
    # Durable reservation of every potentially charged date before any call.
    commit_new(root, repo, token, paths, "Reserve bounded handball research calls")


def validate_receipt(root, spec, day, relative):
    data = file_path(root, relative).read_bytes()
    if len(data) > 1024 * 16:
        raise Hold("invalid-receipt")
    try:
        r = json.loads(data)
        if (type(r.get("schema")) is not int or r["schema"] != 1 or r["scope"] != spec.key or
            r["day"] != day or r["run"] != spec.run or type(r["attempted"]) is not bool):
            raise Hold("invalid-receipt")
        if r["status"] == "hold":
            if (set(r) != {"schema", "scope", "day", "run", "attempted", "status", "reason", "time"} or
                not isinstance(r["reason"], str) or not re.fullmatch(r"[a-z0-9-]{1,60}", r["reason"])):
                raise Hold("invalid-receipt")
            return False
        if (r["status"] not in ("ok", "no-usable") or r["attempted"] is not True or
            set(r) != {"schema", "scope", "day", "run", "attempted", "status", "time",
                       "charged", "request_id", "count", "finals", "halves", "sha256"} or
            not isinstance(r["request_id"], str) or
            not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", r["request_id"])):
            raise Hold("invalid-receipt")
        if uint(r["charged"]) != 1 or not 0 <= uint(r["halves"]) <= uint(r["finals"]) <= uint(r["count"]):
            raise Hold("invalid-receipt")
        if (r["status"] == "ok") != bool(r["finals"] and r["halves"]):
            raise Hold("invalid-receipt")
        if not re.fullmatch(r"[a-f0-9]{64}", r["sha256"]):
            raise Hold("invalid-receipt")
        gz = file_path(root, spec.path(day, "json.gz"))
        if gz.stat().st_size > MAX_BYTES + 1024 * 1024:
            raise Hold("invalid-archive-size")
        raw = gz.read_bytes()
        if hashlib.sha256(raw).hexdigest() != r["sha256"]:
            raise Hold("archive-checksum-mismatch")
        # Integrity of complete gzip stream and bounded expansion.
        with gzip.open(gz, "rb") as f:
            expanded = f.read(MAX_BYTES + 1024 * 1024 + 1)
        if len(expanded) > MAX_BYTES + 1024 * 1024:
            raise Hold("invalid-archive-size")
        body = json.loads(expanded)
        if (body.get("date") != day or body.get("count") != r["count"] or
            not isinstance(body.get("events"), list) or len(body["events"]) != r["count"]):
            raise Hold("invalid-archive")
    except (KeyError, TypeError, ValueError, AttributeError, OSError):
        raise Hold("invalid-receipt") from None
    return True


def save(root, repo, token, spec):
    if spec.mode != "harvest" or not spec.attested:
        raise Hold("owner-free-attestation-required")
    paths = []
    stopped = False
    for day in spec.days:
        verify_claim(root, spec, day)
        receipt_path = spec.path(day, "receipt.json")
        archive_path = spec.path(day, "json.gz")
        has_receipt = file_path(root, receipt_path).is_file()
        has_archive = file_path(root, archive_path).is_file()
        if stopped and (has_receipt or has_archive):
            raise Hold("unexpected-after-stop")
        if not has_receipt:
            if has_archive:
                raise Hold("orphan-archive")
            stopped = True
            continue
        has_data = validate_receipt(root, spec, day, receipt_path)
        if has_archive != has_data:
            raise Hold("archive-receipt-mismatch")
        paths.append(receipt_path)
        if has_data:
            paths.append(archive_path)
        status = json.loads(file_path(root, receipt_path).read_bytes())["status"]
        if status != "ok":
            stopped = True
    # Append only these exact paths on the same writer branch; no rebase/retry.
    commit_new(root, repo, token, paths, "Archive bounded handball research responses")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("pull", "reserve", "save"))
    args = parser.parse_args()
    try:
        spec = spec_from_env(os.environ, now_utc())
        if spec.mode != "harvest" or not spec.attested:
            raise Hold("wrong-mode")
        repo, token = private_credentials()
        if args.command == "pull":
            ensure_checkout(repo, token)
        elif args.command == "reserve":
            reserve(STATE, repo, token, spec)
        else:
            save(STATE, repo, token, spec)
    except Exception:
        print("status=failed time=" + now_utc().isoformat())
        return 1
    print("status=ok time=" + now_utc().isoformat())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
