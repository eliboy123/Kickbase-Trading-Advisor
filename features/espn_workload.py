"""Public ESPN schedule coverage for next Bundesliga fixtures. No credentials sent."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
import re
import unicodedata
import tempfile
import time
import requests

ESPN="https://site.api.espn.com/apis/site/v2/sports/soccer"
LEAGUES=("ger.1","ger.dfb_pokal","uefa.champions","uefa.europa","uefa.europa.conf")
def normalize(name):
    name=unicodedata.normalize("NFKD",str(name or "").casefold().replace("ß","ss"))
    return re.sub(r"[^a-z0-9]","",name)

# Explicit aliases, never fuzzy matching by arbitrary substring.
ALIASES = (
    ("Bayern","Bayern Munich","Bayern München","FC Bayern München"),
    ("Dortmund","Borussia Dortmund","BVB"),
    ("Leipzig","RB Leipzig","RasenBallsport Leipzig"),
    ("Leverkusen","Bayer Leverkusen","Bayer 04 Leverkusen"),
    ("Frankfurt","Eintracht Frankfurt"),
    ("Stuttgart","VfB Stuttgart"),
    ("Freiburg","SC Freiburg"),
    ("Mainz","Mainz 05","1. FSV Mainz 05","FSV Mainz 05"),
    ("Augsburg","FC Augsburg"),
    ("Hoffenheim","TSG Hoffenheim","TSG 1899 Hoffenheim"),
    ("Bremen","Werder Bremen","SV Werder Bremen"),
    ("Union Berlin","1. FC Union Berlin","FC Union Berlin"),
    ("M'gladbach","Gladbach","Borussia Mönchengladbach","Borussia Monchengladbach","Borussia M'Gladbach"),
    ("Köln","Cologne","FC Cologne","1. FC Köln","FC Köln"),
    ("Hamburg","Hamburger SV","HSV"),
    ("Schalke","Schalke 04","FC Schalke 04"),
    ("Paderborn","SC Paderborn","SC Paderborn 07"),
    ("Elversberg","SV Elversberg","SV 07 Elversberg"),
    ("Wolfsburg","VfL Wolfsburg"),("Heidenheim","1. FC Heidenheim","FC Heidenheim"),
    ("St. Pauli","FC St. Pauli"),("Kiel","Holstein Kiel"),
    ("Bochum","VfL Bochum"),("Düsseldorf","Fortuna Düsseldorf"),
)
_ALIAS={normalize(n):normalize(group[0]) for group in ALIASES for n in group}
def canonical(name):
    n=normalize(name)
    return _ALIAS.get(n,n)


def parse_date(x):
    d=datetime.fromisoformat(x.replace("Z","+00:00"))
    if d.tzinfo is None:
        raise ValueError("naive date")
    return d.astimezone(timezone.utc)

def daily(league,day):
    date=day.strftime("%Y%m%d")
    cache=Path(os.getenv("KICKBASE_ESPN_CACHE",".espn_cache"))
    path=cache/f"{league}-{date}.json"
    try:
        ttl=7*86400 if day<datetime.now(timezone.utc).date()-timedelta(days=3) else 3600
        if 0<=time.time()-path.stat().st_mtime<ttl:
            return parse_events(json.loads(path.read_text()))
    except (OSError,ValueError,TypeError):
        pass
    for attempt in range(2):
        try:
            resp=requests.get(f"{ESPN}/{league}/scoreboard",params={"dates":date,"limit":1000},timeout=(4,10))
            resp.raise_for_status()
            payload=resp.json()
            rows=parse_events(payload)
            break
        except (requests.RequestException,ValueError,TypeError) as exc:
            if attempt or (isinstance(exc,requests.HTTPError) and exc.response is not None and exc.response.status_code not in (429,500,502,503,504)):
                raise
            time.sleep(1)
    try:
        cache.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w",dir=cache,delete=False) as f:
            json.dump(payload,f)
            tmp=Path(f.name)
        tmp.replace(path)
    except OSError:
        pass
    return rows

def parse_events(payload):
    events=payload.get("events")
    if not isinstance(events,list) or len(events)>=1000 or (isinstance(payload.get("count"),int) and payload["count"]>len(events)):
        raise ValueError("missing or truncated ESPN events")
    rows=[]
    for e in events:
        comps=e.get("competitions",[])
        if len(comps)!=1:
            raise ValueError("ambiguous competition")
        comp=comps[0]
        status=comp.get("status",e.get("status",{})).get("type",{})
        name=status.get("name","")
        if name in ("STATUS_CANCELED","STATUS_POSTPONED","STATUS_ABANDONED"):
            continue
        sides=comp.get("competitors",[])
        if len(sides)!=2 or not e.get("id"):
            raise ValueError("missing event or teams")
        teams={}
        for side in sides:
            t=side["team"]
            if not t.get("id"):
                raise ValueError("missing ESPN team id")
            teams[str(t["id"])]={canonical(t[k]) for k in ("displayName","shortDisplayName","name") if t.get(k)}
        if len(teams)!=2:
            raise ValueError("duplicate teams")
        state="completed" if status.get("completed") is True else "scheduled" if status.get("state")=="pre" else "live" if status.get("state")=="in" else "unknown"
        rows.append(dict(id=str(e["id"]),date=parse_date(comp.get("date") or e["date"]),teams=teams,state=state))
    return rows

def collect_workload(names, fixtures, target_day, now, fetch=daily, quiet=False):
    targets={t:m["date"] for m in fixtures if m["day"]==target_day for t in (m["home"],m["away"]) if t in names}
    if not targets:
        return {},["no target fixtures"]
    start=min(targets.values())-timedelta(days=7)
    finish=max(targets.values())
    first=start.date()-timedelta(days=1)
    last=finish.date()+timedelta(days=1)
    jobs=[(league,first+timedelta(days=i)) for league in LEAGUES for i in range((last-first).days+1)]
    def safe(job):
        league,day=job
        try:
            return league,day,fetch(league,day),None
        except Exception as exc:
            return league,day,[],f"{league} {day}: {type(exc).__name__}: {str(exc)[:160]}"
    with ThreadPoolExecutor(max_workers=5) as pool:
        responses=list(pool.map(safe,jobs))
    failures=[err for _,_,_,err in responses if err]
    unique={}
    for league,_,rows,_ in responses:
        for row in rows:
            unique[(league,row["id"])]=dict(row,league=league)
    mapping={}
    for t,name in names.items():
        ids={eid for row in unique.values() if row["league"]=="ger.1" for eid,aliases in row["teams"].items() if canonical(name) in aliases}
        if len(ids)==1:
            mapping[t]=next(iter(ids))
    mapping={k:v for k,v in mapping.items() if list(mapping.values()).count(v)==1}
    result={}
    for t,kickoff in targets.items():
        lo=kickoff-timedelta(days=7)
        relevant_failures=[err for league,date,_,err in responses if err and lo.date()-timedelta(days=1)<=date<=kickoff.date()+timedelta(days=1)]
        eid=mapping.get(t)
        if not eid or relevant_failures:
            result[t]={"known":False,"reason":"unmapped club" if not eid else "incomplete ESPN coverage"}
            continue
        rows=[r for r in unique.values() if eid in r["teams"] and lo<=r["date"]<kickoff]
        # Cross-check every known completed Bundesliga fixture against ESPN.
        bl=[m for m in fixtures if t in (m["home"],m["away"]) and lo<=m["date"]<kickoff and m["finished"]]
        espn_bl=[r for r in rows if r["league"]=="ger.1" and r["state"]=="completed"]
        if any(not any(abs((r["date"]-m["date"]).total_seconds())<=3600 for r in espn_bl) for m in bl):
            result[t]={"known":False,"reason":"Bundesliga cross-check failed"}
            continue
        if any(r["state"] in ("unknown","live") or (r["date"]<now and r["state"]!="completed") or (r["date"]>now and r["state"]=="completed") for r in rows):
            result[t]={"known":False,"reason":"unresolved match status"}
            continue
        # Reject cross-competition duplicate events rather than double count.
        if len({r["id"] for r in rows})!=len(rows):
            result[t]={"known":False,"reason":"duplicate cross-competition event"}
            continue
        rows.sort(key=lambda r:r["date"])
        completed=[r for r in rows if r["state"]=="completed"]
        projected=[r for r in rows if r["state"]=="scheduled"]
        rest=(kickoff-rows[-1]["date"]).total_seconds()/3600 if rows else None
        result[t]=dict(known=True,rest_hours=rest,played_7d=len(completed),scheduled_7d=len(projected),
                       extra_7d=sum(r["league"]!="ger.1" for r in rows),
                       last_league=rows[-1]["league"] if rows else None,
                       last_kickoff=rows[-1]["date"].isoformat() if rows else None,
                       events=[dict(id=r["id"],competition=r["league"],kickoff=r["date"].isoformat(),state=r["state"]) for r in rows])
    if not quiet:
        print(f"ESPN schedule coverage: {len(mapping)}/{len(names)} mapped clubs; {len(jobs)-len(failures)}/{len(jobs)} date requests; {sum(v.get('known',False) for v in result.values())}/{len(targets)} complete workloads")
    if not quiet:
        for err in failures:
            print("ESPN source failure:",err)
    return result,failures
