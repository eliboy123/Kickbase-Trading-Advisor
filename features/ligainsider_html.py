"""Private, opt-in public LigaInsider lineup reader. No login, no bypass."""
import json
import os
import re
import tempfile
import sqlite3
from collections import Counter
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup
from features.espn_workload import canonical, normalize

BASE = "https://www.ligainsider.de"
AGENT = "KickbaseAdvisorPrivate/1.0"
BERLIN = ZoneInfo("Europe/Berlin")
TEAM_PATHS = {
    "Bayern":"fc-bayern-muenchen/1", "Dortmund":"borussia-dortmund/14",
    "Leipzig":"rb-leipzig/1311", "Leverkusen":"bayer-04-leverkusen/4",
    "Frankfurt":"eintracht-frankfurt/3", "Stuttgart":"vfb-stuttgart/12",
    "Freiburg":"sc-freiburg/18", "Mainz":"1-fsv-mainz-05/17",
    "Augsburg":"fc-augsburg/21", "Hoffenheim":"tsg-hoffenheim/10",
    "Bremen":"sv-werder-bremen/2", "Union Berlin":"1-fc-union-berlin/1246",
    "M'gladbach":"borussia-moenchengladbach/5", "Köln":"1-fc-koeln/15",
    "Hamburg":"hamburger-sv/9", "Schalke":"fc-schalke-04/13",
    "Paderborn":"sc-paderborn-07/1249", "Elversberg":"sv-07-elversberg/1331",
}
TEAM_PATHS = {canonical(k):v for k,v in TEAM_PATHS.items()}
PROFILE = re.compile(r"^/([a-z0-9-]+)_(\d+)/?$", re.I)
DATE = r"(\d{2}\.\d{2}\.\d{4})\s*\|\s*(\d{2}:\d{2})"
UPDATE = re.compile(r"Letzte\s+Aktualisierung\s*:.*?(\d{2}\.\d{2}\.\d{4})\s+(\d{2}:\d{2})",re.I)

def clean(text):
    return " ".join(str(text).split())

def stamp(date, clock):
    return datetime.strptime(date+" "+clock,"%d.%m.%Y %H:%M").replace(tzinfo=BERLIN).astimezone(timezone.utc)

def parse_lineup(html, team, opponent, kickoff, now, diagnostics=None, retrieved=None):
    """Only accept one explicit forecast, matching fixture and 11 position columns.
    A multi-player slot is contested, never several certain starters.
    Absence from the formation is not evidence of injury or bench status.
    """
    def reject(reason):
        if diagnostics is not None:
            diagnostics.append(reason)
        return []
    soup=BeautifulSoup(html,"html.parser")
    headings=[h for h in soup.find_all(["h1","h2","h3"]) if normalize(h.get_text(" ",strip=True))=="voraussichtlicheaufstellung"]
    if len(headings)!=1:
        return reject(f"forecast headings={len(headings)}")
    heading=headings[0]
    rows=[]
    prefix=[]
    suffix=[]
    active=False
    for node in heading.next_elements:
        if getattr(node,"name",None) in ("h1","h2","h3"):
            if active:
                break
        if getattr(node,"name",None)=="div" and any(c.startswith("player_position_row") for c in node.get("class",[])):
            if not any(parent in rows for parent in node.parents):
                rows.append(node)
                active=True
        if isinstance(node,str):
            if not active:
                prefix.append(node)
            else:
                suffix.append(node)
    header=clean(" ".join(prefix))
    team_heading=heading.find_next(["h1","h2","h3"])
    if team_heading is not None and canonical(team_heading.get_text(" ",strip=True))!=canonical(team):
        return reject("team heading mismatch")
    m=re.search(DATE+r"\s+gegen\s+(.+)",header,re.I)
    if m:
        actual=stamp(*m.groups()[:2])
        opponent_text=m.group(3).strip()
    else:
        relative=re.search(r"\b(Heute|Morgen)\s*\|?\s*(\d{2}:\d{2})\s+gegen\s+(.+)",header,re.I)
        if not relative or retrieved is None:
            return reject("missing explicit fixture date")
        local_date=retrieved.astimezone(BERLIN).date()+timedelta(days=int(relative.group(1).lower()=="morgen"))
        actual=stamp(local_date.strftime("%d.%m.%Y"),relative.group(2))
        opponent_text=relative.group(3).strip()
    if actual!=kickoff.astimezone(timezone.utc):
        return reject("kickoff mismatch")
    # The opponent is normally the final text in the fixture header.
    # Require exact normalized team name, allowing the explicit aliases.
    if not any(canonical(" ".join(opponent_text.split()[:i]))==canonical(opponent)
               for i in range(1,min(9,len(opponent_text.split())+1))):
        return reject("opponent mismatch")
    update=UPDATE.search(clean(" ".join(suffix)))
    if not update:
        return reject("missing editorial timestamp")
    editorial=stamp(*update.groups())
    if not timedelta(0)<=now-editorial<=timedelta(days=3):
        return reject("editorial timestamp stale or future")
    columns=[]
    for row in rows:
        columns.extend(row.select("div[class*='player_position_column']"))
    columns=[c for c in columns if not any(p in columns for p in c.parents)]
    if len(columns)!=11:
        return reject(f"position groups={len(columns)}")
    result=[]
    seen=set()
    for col in columns:
        players={}
        for link in col.select("a[href]"):
            href=urlparse(link.get("href",""))
            if href.netloc and href.netloc not in ("www.ligainsider.de","ligainsider.de"):
                continue
            match=PROFILE.fullmatch(href.path)
            if not match:
                continue
            slug,li_id=match.groups()
            label=clean(link.get_text(" ",strip=True))
            if not label:
                image=link.find("img",alt=True)
                label=clean(image.get("alt","")) if image else ""
            if li_id not in players or label:
                players[li_id]=(slug,label)
        if not players or len(players)>4:
            return reject("invalid position candidate count")
        for li_id,(slug,label) in players.items():
            if li_id in seen:
                return reject("duplicate player across positions")
            seen.add(li_id)
            result.append(dict(li_id=li_id,slug=slug,label=label,
                               status="starter" if len(players)==1 else "alternative",
                               competition_count=len(players)-1,
                               editorial_at=editorial.isoformat()))
    return result

def id_text(value):
    if isinstance(value,dict):
        value=value.get("i")
    if value is None or isinstance(value,bool):
        return ""
    text=str(value).strip()
    if re.fullmatch(r"\d+(?:\.0+)?",text):
        return str(int(text.split(".")[0]))
    return text

def name_forms(value):
    text=str(value or "")
    return {normalize(text),normalize(text.lower().replace("ä","ae").replace("ö","oe").replace("ü","ue"))}-{""}

def roster_names(competition_id, tid, get, cached_names):
    """Use current club membership, enriching IDs from the local names cache."""
    payload=get(f"/competitions/{competition_id}/teams/{tid}/teamprofile")
    raw=payload.get("it")
    if not isinstance(raw,list):
        raise ValueError(f"unrecognized teamprofile schema: keys={sorted(payload)}")
    rows=[]
    for p in raw:
        if not isinstance(p,dict):
            rows.append({})  # incomplete roster must not imply negative evidence
            continue
        pid=id_text(p.get("i") or p.get("pi"))
        if not pid.isdigit():
            rows.append({})
            continue
        local=cached_names.get((id_text(tid),pid),{})
        first=p.get("fn") or p.get("firstName") or local.get("fn")
        last=p.get("ln") or p.get("lastName") or local.get("ln")
        display=p.get("n") or p.get("pn") or p.get("name")
        rows.append(dict(i=pid,fn=first,ln=last,display=display))
    return rows

def load_cached_names(path="player_data_total.db"):
    """Read only; names are used only with confirmed current club membership."""
    if not Path(path).is_file():
        return {}
    try:
        with sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True) as db:
            rows=db.execute("""SELECT DISTINCT player_id,team_id,first_name,last_name
                FROM player_data_1d WHERE first_name IS NOT NULL OR last_name IS NOT NULL""").fetchall()
        found={}
        for pid,tid,first,last in rows:
            key=(id_text(tid),id_text(pid))
            value=dict(fn=first,ln=last)
            if key in found and found[key]!=value:
                found[key]=None
            else:
                found[key]=value
        return {k:v for k,v in found.items() if v}
    except (OSError,sqlite3.Error,ValueError) as exc:
        print(f"LigaInsider: cached names unavailable ({type(exc).__name__})")
        return {}

def match_players(rows, roster):
    """Exact unique name/slug match within a verified Kickbase club roster."""
    result={}
    for row in rows:
        keys=name_forms(row["slug"]) | name_forms(row["label"])
        matches=[]
        for p in roster:
            last=name_forms(p.get("ln"))
            full=name_forms(str(p.get("fn") or "")+" "+str(p.get("ln") or ""))
            if keys & (last | full | name_forms(p.get("display"))):
                matches.append(p)
        if len(matches)==1:
            pid=id_text(matches[0].get("i"))
            if pid.isdigit():
                if pid in result:
                    result[pid]=None
                else:
                    result[pid]=row
    return {k:v for k,v in result.items() if v is not None}

def not_listed_players(rows, roster, matched):
    """Negative lineup evidence only after every forecast candidate is matched.

    This is not a bench or injury confirmation. An incomplete/ambiguous
    roster or candidate mapping never produces a not_listed observation.
    """
    if not rows or len(matched)!=len(rows):
        return set()
    ids=[id_text(p.get("i")) for p in roster]
    if not ids or any(not pid.isdigit() for pid in ids) or len(set(ids))!=len(ids):
        return set()
    if any(not (name_forms(p.get("ln")) | name_forms(p.get("display"))) for p in roster):
        return set()
    if not set(matched).issubset(ids):
        return set()
    if len({r.get("li_id") for r in matched.values()})!=len(rows):
        return set()
    return set(ids)-set(matched)

def fetch(url, limit=2_000_000):
    with requests.get(url,headers={"User-Agent":AGENT,"Accept":"text/html,text/plain"},timeout=(4,10),allow_redirects=False,stream=True) as resp:
        if resp.status_code!=200:
            raise ValueError(f"HTTP {resp.status_code}")
        data=bytearray()
        for chunk in resp.iter_content(16384):
            data.extend(chunk)
            if len(data)>limit:
                raise ValueError("response too large")
        return data.decode("utf-8",errors="replace")

def permitted():
    # Fail closed if robots.txt cannot be retrieved or parsed.
    robots=RobotFileParser()
    robots.parse(fetch(BASE+"/robots.txt",128_000).splitlines())
    return robots

def cached_html(url, robots):
    if not robots.can_fetch(AGENT,url):
        raise ValueError("robots disallows request")
    folder=Path(os.getenv("LIGAINSIDER_HTML_CACHE",".ligainsider_cache"))
    path=folder/(urlparse(url).path.strip("/").replace("/","-")+".json")
    try:
        cached=json.loads(path.read_text(encoding="utf-8"))
        age=time.time()-float(cached["retrieved"])
        if 0<=age<21600 and cached["url"]==url:
            return cached["html"],datetime.fromtimestamp(cached["retrieved"],timezone.utc)
    except (OSError,ValueError,TypeError,KeyError):
        pass
    time.sleep(max(1,robots.crawl_delay(AGENT) or 0))
    html=fetch(url)
    captured=time.time()
    try:
        folder.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=folder,delete=False) as f:
            tmp=Path(f.name)
            json.dump(dict(url=url,retrieved=captured,html=html),f)
        tmp.replace(path)
    except OSError:
        pass
    return html,datetime.fromtimestamp(captured,timezone.utc)

def schedule_fixtures(payload, day, now):
    """Normalize the authoritative Kickbase schedule and deduplicate fixtures."""
    unique={}
    for group in payload.get("it",[]):
        for m in group.get("it",[]):
            try:
                if int(m["day"])!=int(day):
                    continue
                kickoff=datetime.fromisoformat(str(m["dt"]).replace("Z","+00:00"))
                if kickoff.tzinfo is None or kickoff<=now or str(m.get("st"))!="0":
                    continue
                home,away=id_text(m["t1"]),id_text(m["t2"])
                if not home or not away or home==away:
                    continue
                kickoff=kickoff.astimezone(timezone.utc)
                unique[(home,away,kickoff)]=dict(day=int(day),date=kickoff,home=home,away=away,finished=False)
            except (KeyError,ValueError,TypeError):
                continue
    return list(unique.values())

def collect_html(day, now, matches, names, get, competition_id):
    if os.getenv("LIGAINSIDER_HTML","0")!="1":
        print("LigaInsider HTML: disabled")
        return {}
    names={id_text(t):name for t,name in names.items()}
    try:
        schedule=get(f"/competitions/{competition_id}/matchdays")
        fixtures=schedule_fixtures(schedule,day,now)
    except Exception as exc:
        print(f"LigaInsider: Kickbase schedule unavailable ({type(exc).__name__})")
        return {}
    print(f"LigaInsider input: ST {day}, {len(names)} clubs, {len(fixtures)} verified upcoming fixtures, asof={now.isoformat()}")
    if not fixtures:
        print("LigaInsider: no verified future Kickbase fixtures; no HTML requested")
        return {}
    try:
        robots=permitted()
    except (ValueError,requests.RequestException,OSError) as exc:
        print(f"LigaInsider HTML unavailable: robots check ({type(exc).__name__})")
        return {}
    cached_names=load_cached_names()
    result={}
    covered=0
    matched_total=0
    omitted_total=0
    complete_clubs=0
    reasons=Counter()
    for tid,team in names.items():
        path=TEAM_PATHS.get(canonical(team))
        games=[m for m in fixtures if tid in (m["home"],m["away"])]
        if not path or len(games)!=1:
            reason="unmapped club" if not path else f"fixture count={len(games)}"
            reasons[reason]+=1
            print(f"LigaInsider {team} [{tid}]: {reason}")
            continue
        fixture=games[0]
        opp=names.get(fixture["away"] if fixture["home"]==tid else fixture["home"])
        if not opp:
            reasons["unmapped opponent"]+=1
            print(f"LigaInsider {team}: missing opponent name")
            continue
        # The season-specific page can be more current than the club root.
        local=fixture["date"].astimezone(BERLIN)
        season=local.year if local.month>=7 else local.year-1
        urls=(BASE+"/bundesliga/team/"+path+f"/saison-{season}-{season+1}/", BASE+"/"+path+"/")
        try:
            rows=[]
            for url in urls:
                if not robots.can_fetch(AGENT,url):
                    print(f"LigaInsider {team}: robots disallows candidate URL")
                    continue
                try:
                    html,retrieved=cached_html(url,robots)
                except ValueError as exc:
                    if str(exc) in ("HTTP 404","HTTP 301","HTTP 302"):
                        print(f"LigaInsider {team}: candidate URL unavailable ({exc})")
                        continue
                    raise
                if retrieved>=fixture["date"] or datetime.now(timezone.utc)>=fixture["date"]:
                    reasons["post kickoff"]+=1
                    print(f"LigaInsider {team}: rejected post-kickoff retrieval ({retrieved.isoformat()})")
                    break
                diagnostics=[]
                rows=parse_lineup(html,team,opp,fixture["date"],max(now,retrieved),diagnostics,retrieved)
                if rows:
                    break
                print(f"LigaInsider {team}: candidate rejected: {', '.join(diagnostics)}")
            if not rows:
                reasons["unverified HTML"]+=1
                print(f"LigaInsider {team}: no verified current XI vs {opp} at {fixture['date'].isoformat()}")
                continue
            roster=roster_names(competition_id,tid,get,cached_names)
            matched=match_players(rows,roster)
            named=sum(bool(p.get("ln") or p.get("display")) for p in roster)
            print(f"LigaInsider {team}: parsed={len(rows)}, roster={len(roster)}, named={named}, matched={len(matched)}")
            if not matched:
                reasons["no player matches"]+=1
                continue
            covered+=1
            matched_total+=len(matched)
            for pid,row in matched.items():
                result[pid]=dict(status=row["status"],team=team,matchday=int(day),
                    source_url=url,observed_at=retrieved.isoformat(),
                    editorial_at=row["editorial_at"],competition_count=row["competition_count"],
                    ligainsider_id=row["li_id"])
            omitted=not_listed_players(rows,roster,matched)
            if omitted:
                complete_clubs+=1
                omitted_total+=len(omitted)
                for pid in sorted(omitted):
                    result[pid]=dict(status="not_listed",team=team,matchday=int(day),
                        source_url=url,observed_at=retrieved.isoformat(),
                        editorial_at=rows[0]["editorial_at"],
                        evidence="complete_lineup_and_current_club_roster",
                        competition_count=None,ligainsider_id=None)
                print(f"LigaInsider {team}: not_listed={len(omitted)} (not an injury/bench confirmation)")
            elif len(matched)<len(rows) or len(roster)>len(matched):
                print(f"LigaInsider {team}: incomplete identity coverage; no not_listed inference")
        except (ValueError,TypeError,KeyError,AttributeError,OSError,requests.RequestException) as exc:
            reasons[type(exc).__name__]+=1
            print(f"LigaInsider {team}: unavailable ({type(exc).__name__}: {str(exc)[:180]})")
            if isinstance(exc,ValueError) and str(exc) in ("HTTP 403","HTTP 429"):
                print("LigaInsider: server denied or rate-limited requests; stopping.")
                break
    print(f"LigaInsider HTML: {covered}/{len(names)} teams, {matched_total} matched lineup candidates; {omitted_total} not_listed from {complete_clubs} clubs; {len(result)} total observations; skipped={dict(reasons)}")
    return result
