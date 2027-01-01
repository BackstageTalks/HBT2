"""Manual, one-request-per-verified-account REcodeX HB research, never a live feed."""
from collections import Counter
from datetime import datetime, date, timedelta, timezone
import csv, hashlib, io, json, os, re, sys, tempfile, unicodedata
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import HTTPError

HOST = "handballapi.p.rapidapi.com"
BASE = "https://" + HOST + "/api/handball"
ALIASES = ("RAPIDAPI_KEY","RAPIDAPI_KEY_B","RAPIDAPI_KEY_BT","RAPIDAPI_KEY_D",
           "RAPIDAPI_KEY_HBTBT","RAPIDAPI_KEY_K","RAPIDAPI_KEY_L","RAPIDAPI_KEY_M","RAPIDAPI_KEY_TTTBT")
CAP = 50
ROOT = Path("research/recodex-handball")
STATE_BRANCH = "recodex-hb-pilot-state"
REPO = "BackstageTalks/hbt"
CODE_REPO = "BackstageTalks/HBT2"
APPROVAL = "RECODEX HB ONE CALL PER VERIFIED ACCOUNT"
UTC = timezone.utc
MAX_BYTES = 16_000_000
SHA = re.compile(r"[0-9a-f]{40}\Z")
SAFE = re.compile(r"[a-z0-9-]{1,60}\Z")
ACCOUNT = re.compile(r"[a-z0-9]{8,40}\Z")

class Hold(ValueError): pass
def require(ok, reason="invalid-evidence"):
    if not ok: raise Hold(reason)
def obj(x): return x if isinstance(x,dict) else {}
def native(x): return type(x) is int and 0 < x <= (1<<53)-1
def count(x): return type(x) is int and 0 <= x <= 300
def clean_text(x): return isinstance(x,str) and 0 < len(x) <= 300 and not any(ord(c)<32 for c in x)
def now(): return datetime.now(UTC)
def dt(x):
    try:
        v=datetime.fromisoformat(x.replace("Z","+00:00"))
        require(v.utcoffset()==timedelta(0),"non-utc")
        return v
    except (AttributeError,TypeError,ValueError,OverflowError):
        raise Hold("invalid-timestamp") from None
def day(x):
    try:
        d=date.fromisoformat(x)
        require(d.isoformat()==x,"invalid-day")
        return d
    except (ValueError, TypeError): raise Hold("invalid-day") from None
def pairs(items):
    o={}
    for k,v in items:
        require(k not in o,"duplicate-json")
        o[k]=v
    return o
def parse(x): return json.loads(x,object_pairs_hook=pairs,parse_constant=lambda _:require(False,"invalid-json"))
def packed(x): return (json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()
def iso(x): return x.isoformat()

def gate(env):
    require(env.get("GITHUB_REPOSITORY")==CODE_REPO and env.get("GITHUB_REF")=="refs/heads/main"
            and env.get("GITHUB_EVENT_NAME")=="workflow_dispatch" and env.get("GITHUB_RUN_ATTEMPT")=="1"
            and env.get("SPORT_SPLIT_ENABLED")=="on" and env.get("HBT_RECODEX_PILOT_ENABLED")=="on"
            and env.get("HBT_RECODEX_APPROVAL")==APPROVAL and bool(SHA.fullmatch(env.get("GITHUB_SHA","")))
            and env.get("HBT_RECODEX_APPROVED_SHA")==env.get("GITHUB_SHA"),"gate-closed")
    require(re.fullmatch(r"[0-9a-f]{64}",env.get("HBT_RECODEX_PLAN_SHA","")),"plan-pin-invalid")

def plan(env, clock, payload):
    gate(env)
    require(hashlib.sha256(payload).hexdigest()==env["HBT_RECODEX_PLAN_SHA"],"plan-pin-invalid")
    p=parse(payload)
    require(isinstance(p,dict) and set(p)=={"verified_at","free_hard_cap","no_paid","no_shared_consumer","independent_accounts","phase","hdb_sha","approved_rows"}
            and isinstance(p["hdb_sha"],str) and SHA.fullmatch(p["hdb_sha"]) and p["phase"] in ("discovery","native-detail") and type(p["free_hard_cap"]) is int and p["free_hard_cap"]==CAP and all(p[k] is True for k in ("no_paid","no_shared_consumer","independent_accounts")),"plan-unverified")
    verified=dt(p["verified_at"])
    require(timedelta(0)<=clock-verified<=timedelta(minutes=10),"proof-stale")
    rows=p["approved_rows"]
    require(isinstance(rows,list) and 1<=len(rows)<=len(ALIASES),"invalid-plan")
    aliases=set(); accounts=set(); targets=set()
    for r in rows:
        require(isinstance(r,dict) and set(r)=={"alias","account","remaining","reset","bandwidth_free_bytes","target"},"invalid-plan")
        a,c=r["alias"],r["account"]
        require(a in ALIASES and isinstance(c,str) and ACCOUNT.fullmatch(c) and a not in aliases and c not in accounts,"duplicate-account")
        aliases.add(a); accounts.add(c)
        require(type(r["remaining"]) is int and 1<=r["remaining"]<=CAP,"quota-unverified")
        # Basic bandwidth overage is billed, so require separately attested ample free headroom.
        require(type(r["bandwidth_free_bytes"]) is int and 1_000_000_000<=r["bandwidth_free_bytes"]<=10_240_000_000,"bandwidth-unverified")
        reset=dt(r["reset"])
        require(timedelta(minutes=2)<reset-clock<=timedelta(days=1),"invalid-reset-window")
        target=r["target"]
        path=route(target,clock)
        require(path not in targets and ((p["phase"]=="discovery" and target["kind"]=="category") or (p["phase"]=="native-detail" and target["kind"] in ("detail","statistics","lineups"))),"duplicate-or-unapproved-route")
        targets.add(path)
    return p

def route(target,clock):
    require(isinstance(target,dict),"invalid-target")
    kind=target.get("kind")
    if kind=="categories":
        require(set(target)=={"kind"},"invalid-target")
        return "/tournament/categories"
    if kind=="category":
        require(set(target)=={"kind","category","day"} and native(target["category"]),"invalid-target")
        d=day(target["day"])
        require(date(2020,1,1)<=d<clock.date(),"invalid-day")
        return f"/category/{target['category']}/events/{d.day}/{d.month}/{d.year}"
    if kind=="tournament":
        require(set(target)=={"kind","tournament","season","page"} and native(target["tournament"]) and native(target["season"]) and type(target["page"]) is int and 0<=target["page"]<=1000,"invalid-target")
        return f"/unique-tournament/{target['tournament']}/season/{target['season']}/matches/last/{target['page']}"
    require(kind in ("detail","statistics","lineups") and set(target)=={"kind","event_id"} and native(target["event_id"]),"invalid-target")
    return f"/match/{target['event_id']}" + ("/"+kind if kind!="detail" else "")

def quota(headers, row, clock):
    # RapidAPI subscription-limit headers only: never substitute rate-limit/minute.
    vs=[]
    for h in ("x-ratelimit-requests-limit","x-ratelimit-requests-remaining","x-ratelimit-requests-reset"):
        values=headers.get_all(h)
        require(isinstance(values,list) and len(values)==1 and re.fullmatch(r"[0-9]{1,10}",values[0]),"quota-headers-unverified")
        vs.append(int(values[0]))
    limit,left,reset=vs
    require(limit==CAP and left==row["remaining"]-1,"quota-delta-unverified")
    target=dt(row["reset"])
    # The documented reset value may be seconds remaining or epoch seconds.
    until=(target-clock).total_seconds()
    require(until>0 and (abs(reset-until)<=60 or abs(reset-target.timestamp())<=60),"quota-reset-unverified")
    return left

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def transport(key,target,row,clock):
    url=BASE+route(target,clock)
    req=Request(url,headers={"X-RapidAPI-Key":key,"X-RapidAPI-Host":HOST,"Accept":"application/json","User-Agent":"BlinQ-HB-pilot/1.0"})
    try:
        try:
            response=build_opener(ProxyHandler({}),NoRedirect()).open(req, timeout=30)
        except HTTPError as exc:
            if exc.code != 204:
                raise Hold("http-"+str(exc.code) if exc.code in (401,403,429) else "http-error") from None
            response=exc
        with response:
            require(response.geturl()==url and response.code in (200,204),"http-error")
            left=quota(response.headers,row,now())
            if response.code==204:
                return None,b"",left
            raw=response.read(MAX_BYTES+1)
            require(len(raw)<=MAX_BYTES,"too-large")
            value=parse(raw)
            require(isinstance(value,dict) and not value.get("error"),"invalid-response")
            return value,raw,left
    except Hold: raise
    except Exception: raise Hold("transport-or-json") from None

def signature(event, target):
    e=obj(event); tournament=obj(e.get("tournament")); unique=obj(tournament.get("uniqueTournament")); category=obj(tournament.get("category"))
    h,a=obj(e.get("homeTeam")),obj(e.get("awayTeam"))
    ids=(e.get("id"),unique.get("id"),h.get("id"),a.get("id"))
    require(all(native(x) for x in ids) and ids[2]!=ids[3],"invalid-native-id")
    cat=category.get("id",obj(unique.get("category")).get("id"))
    require(native(cat),"invalid-category")
    for x in (category,obj(unique.get("category"))):
        s=obj(x.get("sport")).get("slug")
        require(s in (None,"handball"),"wrong-sport")
    require(clean_text(h.get("name")) and clean_text(a.get("name")),"invalid-team")
    status=obj(e.get("status")); require(status.get("type")=="finished" and status.get("code")==100,"not-regulation-final")
    stamp=e.get("startTimestamp"); require(native(stamp),"invalid-time")
    start=datetime.fromtimestamp(stamp,UTC)
    require(date(2020,1,1)<=start.date()<now().date(),"invalid-time")
    if target["kind"]=="day": require(start.date()==day(target["day"]),"scope-mismatch")
    if target["kind"]=="category":
        require(cat==target["category"] and start.date()==day(target["day"]),"scope-mismatch")
    if target["kind"]=="tournament":
        require(unique.get("id")==target["tournament"] and obj(e.get("season")).get("id")==target["season"],"scope-mismatch")
    scores=(obj(e.get("homeScore")),obj(e.get("awayScore")))
    ft=tuple(s.get("current") for s in scores)
    require(all(count(x) and x<=120 for x in ft) and sum(ft)>=30,"invalid-final")
    halves=[]
    for s,x in zip(scores,ft):
        require(s.get("normaltime",x)==x and all(s.get(k) in (None,0) for k in ("overtime","period3","period4","penalties")),"not-regulation-final")
        p=(s.get("period1"),s.get("period2"))
        if all(count(v) for v in p):
            require(sum(p)==x,"period-conflict")
        else: p=None
        halves.append(p)
    ht=[halves[0][0],halves[1][0]] if all(v is not None for v in halves) else None
    h2=[halves[0][1],halves[1][1]] if ht is not None else None
    require(ht is None or sum(ht)>0 and sum(h2)>0,"period-conflict")
    return {"event_id":ids[0],"competition_id":ids[1],"category_id":cat,
            "home_id":ids[2],"away_id":ids[3],"home":h["name"],"away":a["name"],
            "start_utc":iso(start),"final":list(ft),"first":ht,"second":h2,"canonical_id":None}

METRICS={"goals":"goals","shots":"shots","total shots":"shots","goalkeeper saves":"saves","saves":"saves",
         "7m goals":"seven_m_goals","7 m goals":"seven_m_goals","7 meter goals":"seven_m_goals",
         "7m penalties":"seven_m_attempts","7m shots":"seven_m_attempts","7 meter penalties":"seven_m_attempts",
         "turnovers":"turnovers","2 min suspensions":"suspensions"}
def metrics(body, prior):
    facts={}
    blocks=body.get("statistics")
    require(isinstance(blocks,list),"statistics-shape")
    for b in blocks:
        if obj(b).get("period")!="ALL": continue
        for g in obj(b).get("groups",[]):
            for i in obj(g).get("statisticsItems",[]):
                x=obj(i); name=x.get("name")
                name=METRICS.get(" ".join(name.casefold().split())) if isinstance(name,str) else None
                if name is None: continue
                pair=[x.get("homeValue"),x.get("awayValue")]
                if not all(count(n) for n in pair): continue
                require(name not in facts or facts[name]==pair,"metric-conflict")
                facts[name]=pair
    ft=prior["final"]
    require(facts.get("goals",ft)==ft,"final-conflict")
    require("shots" not in facts or all(s>=g for s,g in zip(facts["shots"],ft)),"invalid-shots")
    require("seven_m_goals" not in facts or "seven_m_attempts" not in facts or all(g<=a for g,a in zip(facts["seven_m_goals"],facts["seven_m_attempts"])),"invalid-seven-m")
    return facts

def lineups(body):
    sides=[]
    for side in ("home","away"):
        players=obj(body.get(side)).get("players")
        require(isinstance(players,list) and players,"lineup-shape")
        ids=[obj(obj(p).get("player")).get("id") for p in players]
        require(all(native(i) for i in ids) and len(set(ids))==len(ids),"lineup-identity")
        sides.append(ids)
    require(not set(sides[0]).intersection(sides[1]),"lineup-conflict")
    return {"home_player_ids":sides[0],"away_player_ids":sides[1]}

def verify_detail(body,prior):
    for k in ("eventId","matchId"):
        require(k not in body or body[k]==prior["event_id"],"detail-id-conflict")
    embedded=obj(body.get("event"))
    require("id" not in embedded or embedded["id"]==prior["event_id"],"detail-id-conflict")
    for side in ("home","away"):
        for context in (body,embedded):
            team=obj(context.get(side+"Team"))
            require("id" not in team or team["id"]==prior[side+"_id"],"team-id-conflict")

def normalize(body,target,prior=None):
    if body is None: return [],Counter({"no_data":1})
    kind=target["kind"]; held=Counter()
    if kind=="categories":
        require(isinstance(body,dict) and isinstance(body.get("categories"),list),"categories-shape")
        rows=body["categories"]
        ids=Counter(obj(r).get("id") for r in rows if native(obj(r).get("id")))
        names=Counter(norm(obj(r).get("name")) for r in rows)
        require(all(native(obj(r).get("id")) and clean_text(obj(r).get("name")) and ids[r["id"]]==1 and names[norm(r["name"])]==1 for r in rows),"ambiguous-category")
        return [{"category_id":r["id"],"name":r["name"]} for r in rows],held
    if kind in ("day","category","tournament"):
        require(isinstance(body.get("events"),list),"events-shape")
        require(not body.get("hasMore") and body.get("hasNextPage") is not True,"partial-page")
        rows=body["events"]
        ids=Counter(obj(r).get("id") for r in rows if native(obj(r).get("id")))
        out=[]
        for r in rows:
            try:
                require(ids.get(obj(r).get("id"),0)==1,"duplicate-source")
                out.append(signature(r,target))
            except (Hold,ValueError,TypeError,OverflowError,OSError) as exc:
                held[str(exc) if isinstance(exc,Hold) else "invalid-row"]+=1
        return out,held
    require(prior is not None and prior["event_id"]==target["event_id"],"no-native-prior")
    verify_detail(body,prior)
    if kind=="detail":
        row=signature(obj(body.get("event")),target)
        require(all(row[k]==prior[k] for k in ("event_id","competition_id","category_id","home_id","away_id","start_utc","final")),"native-conflict")
        return [row],held
    facts=metrics(body,prior) if kind=="statistics" else lineups(body)
    return [dict(prior,**{kind:facts})],held

def norm(value):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD",value.casefold())
                          if not unicodedata.combining(c)).split()) if isinstance(value,str) else ""
def score(value):
    return list(map(int,value.split("-"))) if isinstance(value,str) and re.fullmatch(r"[0-9]{1,3}-[0-9]{1,3}",value) else None
def comparison(values,index):
    # This is corroboration, not cross-provider proof or canonical identity.
    result=Counter(); cells=0
    for v in values:
        key=(dt(v["start_utc"]),norm(v["home"]),norm(v["away"]))
        matches=index.get(key,[])
        if len(matches)!=1:
            result["ambiguous" if matches else "unlinked"]+=1; continue
        d=matches[0]
        if d["held"]:
            result["overlay_or_duplicate_held"]+=1; continue
        if score(d.get("score"))!=v["final"]:
            result["score_conflict"]+=1; continue
        if v.get("first") is None:
            result["missing_provider_halves"]+=1; continue
        fill=0; conflict=False
        for field in ("first","second"):
            if d.get(field)=="": fill+=1
            elif score(d.get(field))!=v[field]: conflict=True
        if conflict:
            result["period_conflict"]+=1; continue
        result["name_time_score_gap" if fill else "already_complete"]+=1; cells+=fill
    return dict(result),cells

class Archive:
    """Dedicated pre-provisioned private branch, immutable append + readback."""
    def __init__(self,path,*,bootstrap=False):
        import sport_state
        self.s=sport_state
        repo,token=sport_state.credentials()
        require(repo==REPO,"wrong-private-repo")
        sport_state.verify_private(repo,token)
        self.token=token; self.repo=repo; self.path=Path(path);self.remote=f"https://github.com/{repo}.git"
        self.path.mkdir()
        self.git("init","-q");self.git("config","core.hooksPath","/dev/null");self.git("remote","add","origin",self.remote)
        if bootstrap:
            self.bootstrap_if_absent()
        expected=self.remote_sha()
        self.git("fetch","--depth=1","--no-tags","origin",f"refs/heads/{STATE_BRANCH}",authenticated=True)
        require(self.git("rev-parse","FETCH_HEAD").decode().strip()==expected,"state-advanced")
        self.git("checkout","-q","-b",STATE_BRANCH,"FETCH_HEAD")
        self.clean()
    def bootstrap_if_absent(self):
        ref=f"refs/heads/{STATE_BRANCH}"
        # A failed query raises. Only a successful empty result permits creation.
        if self.git("ls-remote","--heads","origin",ref,authenticated=True).strip():
            return
        self.git("-c","user.name=BlinQ research","-c","user.email=candidate@users.noreply.github.com",
                 "commit","--allow-empty","-qm","Initialize isolated HB research ledger")
        # Independent root, normal push only: concurrent creation cannot be overwritten.
        self.git("push","-q","origin",f"HEAD:{ref}",authenticated=True)

    def git(self,*a,**kw): return self.s.git(self.path,*a,**kw)
    def remote_sha(self,branch=STATE_BRANCH):
        # Git transport is authoritative for the ref just pushed; REST can lag.
        expected=f"refs/heads/{branch}"
        lines=self.git("ls-remote","--heads","origin",expected,authenticated=True).decode().splitlines()
        require(len(lines)==1 and len(lines[0].split())==2 and lines[0].split()[1]==expected,"state-invalid")
        value=lines[0].split()[0]
        require(isinstance(value,str) and SHA.fullmatch(value),"state-invalid")
        return value
    def clean(self):
        require(self.git("remote","get-url","origin").decode().strip()==self.remote and self.git("branch","--show-current").decode().strip()==STATE_BRANCH
                and not self.git("status","--porcelain","--untracked-files=all")
                and self.git("rev-parse","HEAD").decode().strip()==self.remote_sha(),"state-advanced")
    def safe(self,rel):
        require(rel.is_relative_to(ROOT) and not any(p in {"",".",".."} for p in rel.parts),"invalid-path")
        target=self.path
        for part in rel.parts:
            target=target/part
            require(not target.is_symlink(),"symlink-refused")
        return target
    def append(self,rel,data):
        self.clean()
        require(re.fullmatch(r"research/recodex-handball/(claims|receipts|grants|results)/[0-9a-f]{64}\.json",str(rel)),"invalid-path")
        p=self.safe(rel);p.parent.mkdir(parents=True,exist_ok=True)
        if p.exists():
            require(p.is_file() and p.read_bytes()==data and self.git("show","HEAD:"+str(rel))==data,"private-readback-mismatch")
            return
        with p.open("xb") as f: f.write(data); f.flush(); os.fsync(f.fileno())
        self.git("add","--",str(rel))
        require(self.git("diff","--cached","--name-status","-z")==b"A\0"+str(rel).encode()+b"\0","unexpected-state-files")
        self.git("-c","user.name=BlinQ research","-c","user.email=candidate@users.noreply.github.com","commit","-qm","Append private REcodeX HB pilot evidence")
        self.git("push","-q","origin",f"HEAD:refs/heads/{STATE_BRANCH}",authenticated=True)
        self.clean()
        require(self.git("show","HEAD:"+str(rel))==data,"private-readback-mismatch")
    def hdb_index(self,sha):
        self.clean()
        require(self.remote_sha("hbt-state")==sha,"hdb-pin-changed")
        self.git("fetch","--depth=1","--no-tags","origin","refs/heads/hbt-state",authenticated=True)
        require(self.git("rev-parse","FETCH_HEAD").decode().strip()==sha,"hdb-pin-changed")
        paths=self.git("ls-tree","-r","--name-only",sha,"feed").decode().splitlines()
        blocked=set()
        for p in ("feed/corrections.json","feed/period-enrichments.json"):
            if p in paths:
                value=parse(self.git("show",sha+":"+p))
                require(isinstance(value,dict),"invalid-overlay")
                blocked.update(value)
        feeds=[p for p in paths if re.fullmatch(r"feed/[a-zA-Z0-9._-]+-20[0-9]{2}\.csv",p)]
        require(feeds,"missing-private-feed")
        rows=[]
        for path in feeds:
            raw=self.git("show",sha+":"+path).decode("utf-8-sig")
            for r in csv.DictReader(io.StringIO(raw)):
                if r.get("status")!="Finished": continue
                try: t=dt(r.get("start_utc"))
                except Hold: continue
                h,a=norm(r.get("home")),norm(r.get("away"))
                if not h or not a or h==a or not r.get("id"): continue
                rows.append(((t,h,a),dict(r,league=Path(path).stem[:-5])))
        ids=Counter(r["id"] for _,r in rows)
        index={}
        for key,r in rows:
            index.setdefault(key,[]).append(dict(r,held=r["id"] in blocked or ids[r["id"]]!=1))
        self.clean()
        return index
    def plan_data(self,digest):
        self.clean()
        require(re.fullmatch(r"[0-9a-f]{64}",digest),"plan-pin-invalid")
        p=self.safe(ROOT/"plans"/(digest+".json"))
        require(p.is_file() and p.stat().st_size<=100000,"plan-pin-invalid")
        data=p.read_bytes()
        require(hashlib.sha256(data).hexdigest()==digest,"plan-pin-invalid")
        return data
    def load(self,folder):
        self.clean()
        d=self.safe(ROOT/folder)
        for f in sorted(d.glob("*.json")):
            require(re.fullmatch(r"[0-9a-f]{64}\.json",f.name) and not f.is_symlink(),"unexpected-state-files")
            raw=f.read_bytes()
            if folder in ("grants","results"):
                require(f.stem==hashlib.sha256(raw).hexdigest(),"state-digest-mismatch")
            yield parse(raw)
    def check_claim(self,row,clock,claims):
        for old in claims:
            require(isinstance(old,dict),"invalid-claim")
            if old["alias"]==row["alias"] or old["account"]==row["account"]:
                require(old["alias"]==row["alias"] and old["account"]==row["account"],"account-alias-changed")
                # Prevent a second attempt during provider window or rolling 24 hours.
                require(clock>=dt(old["reset"]) and clock-dt(old["claimed_at"])>=timedelta(days=1),"window-already-claimed")
    def preflight(self,rows,clock):
        require(not any(self.load("grants")), "bulk-collector-owns-quota")
        claims=list(self.load("claims"))
        for row in rows:
            self.check_claim(row,clock,claims)
            if "event_id" in row["target"]: self.prior(row["target"]["event_id"])
    def reserve(self,row,clock):
        self.check_claim(row,clock,list(self.load("claims")))
        record={"schema":1,"alias":row["alias"],"account":row["account"],"reset":row["reset"],
                "claimed_at":iso(clock),"target":row["target"],"remaining_before":row["remaining"],"bandwidth_free_before":row["bandwidth_free_bytes"],"max_calls":1}
        key=hashlib.sha256(packed(record)).hexdigest()
        self.append(ROOT/"claims"/(key+".json"),packed(record))
        return key
    def save(self,key,packet):
        require(self.safe(ROOT/"claims"/(key+".json")).is_file(),"missing-claim")
        self.append(ROOT/"receipts"/(key+".json"),packed(packet))
    def existing_ids(self):
        return {r["event_id"] for p in self.load("receipts") if p.get("status")=="ok" for r in p.get("normalized",[]) if native(r.get("event_id"))}
    def prior(self,event_id):
        rows=[r for p in self.load("receipts") if p.get("status")=="ok" for r in p.get("normalized",[]) if r.get("event_id")==event_id]
        require(rows,"no-native-prior")
        sig=lambda r: tuple(json.dumps(r[k],sort_keys=True) for k in ("event_id","competition_id","category_id","home_id","away_id","start_utc","final"))
        require(len({sig(r) for r in rows})==1,"native-prior-conflict")
        return rows[0]

def run(p,keys,archive,get=transport,clock=now,audit=None):
    audit={} if audit is None else audit
    totals=Counter()
    audit["totals"]=totals
    rows=p["approved_rows"]
    # Full batch preflight: empty secret or duplicate secret => zero network.
    for r in rows:
        audit["alias"]=r["alias"]
        require(isinstance(keys.get(r["alias"]),str) and keys[r["alias"]].strip(),"missing-key")
    require(len({keys[r["alias"]] for r in rows})==len(rows),"duplicate-key")
    audit.pop("alias",None)
    archive.preflight(rows,clock())
    index=archive.hdb_index(p["hdb_sha"])
    seen=archive.existing_ids() if p["phase"]=="discovery" else set()
    for row in rows:
        audit["alias"]=row["alias"]
        t=clock()
        require(timedelta(0)<=t-dt(p["verified_at"])<=timedelta(minutes=10) and t<dt(row["reset"])-timedelta(minutes=2),"proof-stale")
        target=row["target"]; prior=archive.prior(target["event_id"]) if "event_id" in target else None
        key=archive.reserve(row,t)
        packet={"schema":1,"source":"recodex-handball","status":"hold","target":target,"attempted":False,"canonical_ready":0}
        try:
            before=clock()
            require(before<dt(row["reset"])-timedelta(minutes=1) and timedelta(0)<=before-dt(p["verified_at"])<=timedelta(minutes=10),"proof-stale-or-reset")
            packet["attempted"]=True; totals["attempts"]+=1
            body,raw,left=get(keys[row["alias"]],target,row,clock())
            values,held=normalize(body,target,prior)
            if p["phase"]=="discovery":
                fresh=[]
                for value in values:
                    if value["event_id"] in seen:
                        held["previous-native-id-held"]+=1
                        continue
                    fresh.append(value);seen.add(value["event_id"])
                values=fresh
            matches,cells=comparison(values,index) if target["kind"] in ("category","tournament","detail") else ({},0)
            packet.update(status="ok" if values else "no-usable",normalized=values,held=dict(held),hdb_sha=p["hdb_sha"],comparison=matches,candidate_missing_half_fields=cells,source_sha256=hashlib.sha256(raw).hexdigest(),
                          source_bytes=len(raw),remaining_after=left,captured_at=iso(clock()))
        except Exception as exc:
            packet={"schema":1,"source":"recodex-handball","status":"hold","target":target,"attempted":packet["attempted"],"canonical_ready":0,
                    "reason":str(exc) if isinstance(exc,Hold) and SAFE.fullmatch(str(exc)) else "unexpected-hold"}
            archive.save(key,packet)
            raise Hold(packet["reason"]) from None
        # Append once. Any push/readback ambiguity stops without another receipt or request.
        archive.save(key,packet)
        if target["kind"] in ("day","category","tournament","detail"):
            totals["completed"]+=len(values);totals["halves"]+=sum(v.get("first") is not None for v in values)
        totals["stat_values"]+=sum(2*len(v.get("statistics",{})) for v in values)
        totals["lineups"]+=sum("lineups" in v for v in values)
        totals["held"]+=sum(held.values()); totals["candidate_missing_half_fields"]+=cells
        for k,v in matches.items(): totals["comparison_"+k]+=v
    audit.pop("alias",None)
    return dict(totals,canonical_ready=0)

def main():
    status="hold"; reason="unexpected-hold"; result={}; audit={}
    try:
        gate(os.environ)
        keys={a:os.environ.pop(a,"") for a in ALIASES}
        with tempfile.TemporaryDirectory(prefix="hbt-recodex-") as directory:
            archive=Archive(Path(directory)/"state")
            p=plan(os.environ,now(),archive.plan_data(os.environ["HBT_RECODEX_PLAN_SHA"]))
            result=run(p,keys,archive,audit=audit)
        status="ok";reason="none"
    except Hold as exc:
        reason=str(exc) if SAFE.fullmatch(str(exc)) else "unexpected-hold"
    except Exception: pass
    if status!="ok": result=dict(audit.get("totals",{}),canonical_ready=0)
    if audit.get("alias") in ALIASES: result["stopped_alias"]=audit["alias"]
    print(json.dumps({"status":status,"reason":reason,**result},sort_keys=True))
    return 0 if status=="ok" else 1

if __name__=="__main__": sys.exit(main())
