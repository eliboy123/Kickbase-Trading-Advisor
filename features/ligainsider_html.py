"""Private, opt-in public LigaInsider lineup reader. No login, no bypass."""
import json
import os
import re
import tempfile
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

def parse_lineup(html, team, opponent, kickoff, now):
    """Only accept one explicit forecast, matching fixture and 11 position columns.
    A multi-player slot is contested, never several certain starters.
    Absence from the formation is not evidence of injury or bench status.
    """
    soup=BeautifulSoup(html,"html.parser")
    headings=[h for h in soup.find_all(["h1","h2","h3"]) if normalize(h.get_text(" ",strip=True))=="voraussichtlicheaufstellung"]
    if len(headings)!=1:
        return []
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
        return []
    m=re.search(DATE+r"\s+gegen\s+(.+)",header,re.I)
    if not m or stamp(*m.groups()[:2])!=kickoff.astimezone(timezone.utc):
        return []
    # The opponent is normally the final text in the fixture header.
    # Require exact normalized team name, allowing the explicit aliases.
    opponent_text=m.group(3).strip()
    if not any(canonical(" ".join(opponent_text.split()[:i]))==canonical(opponent)
               for i in range(1,min(9,len(opponent_text.split())+1))):
        return []
    update=UPDATE.search(clean(" ".join(suffix)))
    if not update:
        return []
    editorial=stamp(*update.groups())
    if not timedelta(0)<=now-editorial<=timedelta(days=3):
        return []
    columns=[]
    for row in rows:
        columns.extend(row.select("div[class*='player_position_column']"))
    columns=[c for c in columns if not any(p in columns for p in c.parents)]
    if len(columns)!=11:
        return []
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
            return []
        for li_id,(slug,label) in players.items():
            if li_id in seen:
                return []
            seen.add(li_id)
            result.append(dict(li_id=li_id,slug=slug,label=label,
                               status="starter" if len(players)==1 else "alternative",
                               competition_count=len(players)-1,
                               editorial_at=editorial.isoformat()))
    return result

def match_players(rows, roster):
    """Exact unique name/slug match within a verified Kickbase club roster."""
    result={}
    for row in rows:
        keys={normalize(row["slug"]),normalize(row["label"])}-{""}
        matches=[]
        for p in roster:
            last=normalize(p.get("ln"))
            full=normalize(str(p.get("fn") or "")+" "+str(p.get("ln") or ""))
            if keys & ({last,full}-{""}):
                matches.append(p)
        if len(matches)==1:
            pid=str(matches[0].get("i") or "")
            if pid.isdigit():
                if pid in result:
                    result[pid]=None
                else:
                    result[pid]=row
    return {k:v for k,v in result.items() if v is not None}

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

def collect_html(day, now, matches, names, get, competition_id):
    if os.getenv("LIGAINSIDER_HTML","0")!="1":
        return {}
    try:
        robots=permitted()
    except (ValueError,requests.RequestException,OSError) as exc:
        print(f"LigaInsider HTML unavailable: robots check ({type(exc).__name__})")
        return {}
    result={}
    covered=0
    for tid,team in names.items():
        path=TEAM_PATHS.get(canonical(team))
        fixtures=[m for m in matches if m["day"]==day and tid in (m["home"],m["away"]) and m["date"]>now and not m["finished"]]
        if not path or len(fixtures)!=1:
            continue
        fixture=fixtures[0]
        opp=names.get(fixture["away"] if fixture["home"]==tid else fixture["home"])
        if not opp:
            continue
        url=BASE+"/"+path+"/"
        try:
            html,retrieved=cached_html(url,robots)
            if retrieved>=fixture["date"] or datetime.now(timezone.utc)>=fixture["date"]:
                continue
            rows=parse_lineup(html,team,opp,fixture["date"],max(now,retrieved))
            if not rows:
                print(f"LigaInsider {team}: no verified current XI")
                continue
            roster=get(f"/competitions/{competition_id}/teams/{tid}/teamprofile").get("it")
            if not isinstance(roster,list):
                continue
            matched=match_players(rows,roster)
            if not matched:
                continue
            covered+=1
            for pid,row in matched.items():
                result[pid]=dict(status=row["status"],team=team,matchday=day,
                    source_url=url,observed_at=retrieved.isoformat(),
                    editorial_at=row["editorial_at"],competition_count=row["competition_count"],
                    ligainsider_id=row["li_id"])
        except (ValueError,TypeError,KeyError,AttributeError,OSError,requests.RequestException) as exc:
            print(f"LigaInsider {team}: unavailable ({type(exc).__name__})")
            if isinstance(exc,ValueError) and str(exc) in ("HTTP 403","HTTP 429"):
                print("LigaInsider: server denied or rate-limited requests; stopping.")
                break
    print(f"LigaInsider HTML: {covered}/{len(names)} teams, {len(result)} matched players")
    return result
