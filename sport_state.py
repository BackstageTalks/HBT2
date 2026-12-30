"""Private git transport for HBT2. Git output, paths and credentials never enter public logs."""
import argparse
import ast
import base64
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import build_opener, HTTPRedirectHandler, Request

STATE = Path("state")
PRIVATE = Path(".private")
# The reviewed original main revision holds the static inputs and calibrated literals.
SOURCE_REVISION = "585a5d1655f5187b0833a38b8a8284e35b19e841"
BRANCH = "hbt-state"
CODE_REPO = "BackstageTalks/HBT2"
STATIC = ("teams.json", "names.json", "data/nations.csv")
REQUIRED = ("scores.csv", "fixtures.json", "ledger.json", "teams.json", "quotes.json", "usage.json")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def credentials():
    repo = os.environ.get("DATA_REPO", "")
    token = os.environ.get("SPORT_DATA_TOKEN", "")
    if (os.environ.get("GITHUB_REPOSITORY") != CODE_REPO or
            not re.fullmatch(r"BackstageTalks/[A-Za-z0-9._-]+", repo) or
            repo.lower() == CODE_REPO.lower() or not token or
            os.environ.get("GITHUB_EVENT_NAME") in ("pull_request", "pull_request_target")):
        raise ValueError("private repository configuration unavailable")
    return repo, token


def api(path, token):
    request = Request("https://api.github.com/" + path, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with build_opener(NoRedirect()).open(request, timeout=30) as reply:
        return json.load(reply)


def verify_private(repo, token):
    info = api("repos/" + repo, token)
    if info.get("private") is not True or info.get("full_name") != repo:
        raise ValueError("data repository must be private")


def pull_display(repo, token):
    # Only the two display inputs, from the same immutable branch revision.
    prefix = "repos/" + repo + "/"
    revision = api(prefix + "git/ref/heads/" + BRANCH, token)["object"]["sha"]
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("invalid state revision")
    STATE.mkdir()
    for name in ("ledger.json", "teams.json"):
        item = api(prefix + "contents/" + name + "?ref=" + revision, token)
        if item.get("type") != "file" or item.get("encoding") != "base64":
            raise ValueError("display input missing")
        data = base64.b64decode(item["content"])
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if item.get("sha") != blob:
            raise ValueError("display input mismatch")
        (STATE / name).write_bytes(data)


def git(path, *args, authenticated=False):
    env = dict(os.environ)
    env.pop("SPORT_DATA_TOKEN", None)
    # Eliminate inherited trace/config injections; use a one-command HTTP header.
    for key in list(env):
        if key.startswith(("GIT_TRACE", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) or key in (
            "GIT_CURL_VERBOSE", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"
        ):
            env.pop(key)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    if authenticated:
        repo, token = credentials()
        encoded = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env.update(GIT_CONFIG_COUNT="2",
                   GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " + encoded,
                   GIT_CONFIG_KEY_1="http.followRedirects", GIT_CONFIG_VALUE_1="false")
    return subprocess.run(["git", "-C", str(path), *args], env=env, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def write_private(relative, data):
    path = PRIVATE / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def literal_assignments(nodes):
    """Only literal assignments; never import or execute the archived Python source."""
    out = {}
    for node in nodes:
        if not isinstance(node, ast.Assign):
            continue
        try:
            value = ast.literal_eval(node.value)
        except (ValueError, TypeError):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                out[target.id] = value
            elif isinstance(target, ast.Tuple):
                if not isinstance(value, tuple) or len(target.elts) != len(value):
                    continue
                out.update((n.id, v) for n, v in zip(target.elts, value) if isinstance(n, ast.Name))
    return out


def class_values(module, name):
    node = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == name)
    return literal_assignments(node.body)


def runtime_config(model, offer, nations, update):
    models, offers, national, updater = map(ast.parse, (model, offer, nations, update))
    host_node = next(n.value for n in national.body if isinstance(n, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == "HOST" for t in n.targets))
    # Pinned source is a formatted literal with one LEAGUE substitution.
    if not (isinstance(host_node, ast.JoinedStr) and len(host_node.values) == 2 and
            isinstance(host_node.values[0], ast.FormattedValue) and
            isinstance(host_node.values[0].value, ast.Name) and host_node.values[0].value.id == "LEAGUE" and
            isinstance(host_node.values[1], ast.Constant) and
            isinstance(host_node.values[1].value, str) and re.fullmatch(r":\d+", host_node.values[1].value)):
        raise ValueError("unexpected host definition")
    form = next(n for n in updater.body if isinstance(n, ast.FunctionDef) and n.name == "fetch_french")
    keys = [v.value for d in ast.walk(form) if isinstance(d, ast.Dict)
            for k, v in zip(d.keys, d.values) if isinstance(k, ast.Constant) and k.value == "key"
            and isinstance(v, ast.Constant) and isinstance(v.value, str)]
    if len(keys) != 1:
        raise ValueError("unexpected form definition")
    mkeys = ("half_life", "half_life_total", "season_total", "max_age", "prior_margin", "prior_total",
             "newcomer", "margin_cap", "home", "level", "noise_margin", "noise_total", "noise_weight", "spread", "uneven")
    nkeys = ("half_life", "half_life_total", "season_total", "max_age", "prior_margin", "newcomer", "home", "level", "uneven")
    oval = literal_assignments(offers.body)
    mval, nval = class_values(models, "Config"), class_values(national, "Config")
    return {
        "draw_factor": literal_assignments(models.body)["DRAW_FACTOR"],
        "model": {k:mval[k] for k in mkeys},
        "nations": {k:nval[k] for k in nkeys},
        "offer": {k.lower():oval[k] for k in ("MODEL_POWER", "MARKET_POWER", "GOALS_WEIGHT", "GOALS_GAP")},
        "nation_host": literal_assignments(national.body)["LEAGUE"] + host_node.values[1].value,
        "french_form_key": keys[0],
    }


def validate_state():
    for name in REQUIRED:
        if not (STATE / name).is_file() or (STATE / name).is_symlink():
            raise ValueError("required state unavailable")
    usage = json.loads((STATE / "usage.json").read_text())
    if not isinstance(usage, dict) or type(usage.get("calls")) is not int or usage["calls"] < 0:
        raise ValueError("invalid state usage counter")
    if not isinstance(usage.get("day"), str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", usage["day"]):
        raise ValueError("invalid state usage day")
    datetime.fromisoformat(usage["day"])
    ledger = json.loads((STATE / "ledger.json").read_text())
    if not isinstance(ledger.get("picks"), list) or not isinstance(ledger.get("forecasts"), list):
        raise ValueError("invalid ledger")


def pull(display=False):
    repo, token = credentials()
    verify_private(repo, token)
    if display:
        pull_display(repo, token)
        return
    STATE.mkdir()
    git(STATE, "init", "-q")
    git(STATE, "remote", "add", "origin", f"https://github.com/{repo}.git")
    git(STATE, "fetch", "--depth=1", "--no-tags", "origin", f"refs/heads/{BRANCH}", authenticated=True)
    git(STATE, "checkout", "-q", "-b", BRANCH, "FETCH_HEAD")
    validate_state()
    git(STATE, "fetch", "--depth=1", "--no-tags", "origin", SOURCE_REVISION, authenticated=True)
    if git(STATE, "rev-parse", "FETCH_HEAD").decode().strip() != SOURCE_REVISION:
        raise ValueError("private input revision mismatch")
    show = lambda name: git(STATE, "show", SOURCE_REVISION + ":" + name)
    for name in STATIC:
        write_private(name, show(name))
    config = runtime_config(*(show(name).decode() for name in
                              ("hbt_model.py", "hbt_offer.py", "hbt_nations.py", "hdb_update.py")))
    write_private("config.json", (json.dumps(config, allow_nan=False) + "\n").encode())
    if not (STATE / "feed").is_dir():
        git(STATE, "fetch", "--depth=1", "--no-tags", "origin", "refs/heads/hbt-feed", authenticated=True)
        files = git(STATE, "ls-tree", "-r", "--name-only", "FETCH_HEAD").decode().splitlines()
        feed = STATE / "feed"
        feed.mkdir()
        for name in files:
            if re.fullmatch(r"(?:[a-z0-9-]+-20\d\d\.csv|index\.json)", name):
                (feed / name).write_bytes(git(STATE, "show", "FETCH_HEAD:" + name))
        if not (feed / "index.json").is_file() or not list(feed.glob("*.csv")):
            raise ValueError("feed state missing")


def commit_and_push(mode):
    # This cannot run from a PR or against the public code repository.
    repo, _ = credentials()
    if git(STATE, "remote", "get-url", "origin").decode().strip() != f"https://github.com/{repo}.git":
        raise ValueError("unexpected state remote")
    if git(STATE, "branch", "--show-current").decode().strip() != BRANCH:
        raise ValueError("unexpected state branch")
    git(STATE, "config", "user.name", "github-actions")
    # Git requires an identity. Empty email avoids exposing a personal address.
    git(STATE, "config", "user.email", "")
    if mode == "reserve":
        validate_state()
        if set(git(STATE, "diff", "--cached", "--name-only").decode().splitlines()) - {"usage.json"}:
            raise ValueError("unexpected staged state changes")
        git(STATE, "add", "--", "usage.json")
    elif mode == "settle":
        validate_state()
        allowed = {"scores.csv", "ledger.json", "settlement-report.json"}
        if set(git(STATE, "diff", "--cached", "--name-only").decode().splitlines()) - allowed:
            raise ValueError("unexpected staged settlement changes")
        if not (STATE / "settlement-report.json").is_file():
            raise ValueError("settlement report missing")
        git(STATE, "add", "--", *sorted(allowed))
    elif mode == "details":     # research only: nothing the model or the web reads
        validate_state()
        folder = "research/rapid-details-v1"
        if any(not name.startswith(folder + "/") for name in git(STATE, "diff", "--cached", "--name-only").decode().splitlines()):
            raise ValueError("unexpected staged research changes")
        git(STATE, "add", "--", folder)
    elif mode == "crash":
        paths = [name for name in ("usage.json", "feed") if (STATE / name).exists()]
        if paths:
            git(STATE, "add", "--", *paths)
    else:
        validate_state()
        git(STATE, "add", "-A")
    if git(STATE, "diff", "--cached", "--name-only"):
        message = "Reserve price requests" if mode == "reserve" else ("Results-only settlement " if mode == "settle" else "Match details " if mode == "details" else "Daily run ") + datetime.now(timezone.utc).isoformat()
        git(STATE, "commit", "-qm", message)
    push = lambda: git(STATE, "push", "-q", "origin", "HEAD:refs/heads/" + BRANCH, authenticated=True)
    try:
        push()
    except subprocess.CalledProcessError:
        if mode in ("reserve", "details"):      # a claim that was not stored allows no request
            raise
        time.sleep(5)
        push()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("pull", "display", "reserve", "save", "crash", "settle", "details"))
    args = parser.parse_args()
    try:
        if args.command in ("pull", "display"):
            pull(args.command == "display")
        else:
            commit_and_push(args.command)
    except Exception:
        print("status=failed time=" + datetime.now(timezone.utc).isoformat(), file=sys.stderr)
        return 1
    print("status=ok time=" + datetime.now(timezone.utc).isoformat())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
