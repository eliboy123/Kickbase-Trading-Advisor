"""Historical squad reconstruction and teamcenter backfill, read-only API.
Run from repository root: python -m features.matchday_backfill
No credentials or raw API responses are printed or committed.
"""
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
from dotenv import load_dotenv
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.league import get_league_id
from kickbase_api.user import login, get_username

def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Timestamp has no timezone")
    return dt.astimezone(timezone.utc)

def roster(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("No current roster")
    result = {}
    for r in rows:
        pid = str(r.get("i") or "")
        if not pid or pid in result:
            raise ValueError("Ambiguous player ID")
        result[pid] = r.get("n") or r.get("ln") or pid
    return result

def reconstruct(current, events, owner, cutoff):
    result = current.copy()
    issues = []
    for dt, pid, name, bought in sorted(events, key=lambda x:x[0], reverse=True):
        if dt < cutoff:
            break
        if dt == cutoff:
            issues.append("transfer at exact deadline")
        if bought:
            if pid not in result:
                issues.append("purchase missing in reverse roster: " + pid)
            result.pop(pid, None)
        else:
            if pid in result:
                issues.append("sale already in reverse roster: " + pid)
            result[pid] = name
    return result, issues

def player_metrics(cache, pid, cutoff, season):
    if cache is None:
        return None, None, 0
    day = cutoff.astimezone(ZoneInfo("Europe/Berlin")).date()
    # Date-only cache cannot establish the hour of a same-day market update.
    dates = cache.loc[cache.player_id == pid]
    dates = dates.loc[dates.date.notna() & (dates.date < pd.Timestamp(day))]
    if dates.empty:
        return None, None, 0
    values = dates.loc[dates.mv.notna()].sort_values("date")
    market = float(values.iloc[-1].mv) if len(values) else None
    games = dates.loc[dates.md.notna() & (dates.md < pd.Timestamp(day)) &
        (dates.md >= pd.Timestamp(f"{season}-08-01")) & dates.p.notna()]
    games = games.sort_values(["md","date"]).drop_duplicates("md", keep="last").tail(5)
    return (round(float(games.p.mean()),1) if len(games) else None, market, len(games))

def expected_player(cache, pid, cutoff, season, get, history, competition_id=1):
    avg, _, n = player_metrics(cache, pid, cutoff, season)
    if avg is not None:
        return avg, "local_last5", n
    if pid not in history:
        try:
            history[pid] = get(f"/competitions/{competition_id}/players/{pid}/performance")
        except Exception:
            history[pid] = {}
    games = {}
    previous = {}
    for item in (history[pid] or {}).get("it", []):
        if item.get("n") != "Bundesliga":
            continue
        title = item.get("ti")
        for game in item.get("ph", []):
            try:
                dt = timestamp(game["md"])
                points = game.get("p")
                if dt >= cutoff or str(game.get("mdst")) != "2" or type(points) not in (int,float):
                    continue
                if title == f"{season}/{int(season)+1}":
                    games[dt] = points
                elif title == f"{int(season)-1}/{season}":
                    previous[dt] = points
            except (KeyError,ValueError,TypeError):
                continue
    for values, source in ((games,"api_last5"),(previous,"api_previous_season")):
        recent = [values[d] for d in sorted(values)[-5:]]
        if recent:
            return round(sum(recent)/len(recent),1),source,len(recent)
    return None,"missing",0

def main():
    load_dotenv()
    now = datetime.now(timezone.utc)
    season = os.getenv("KICKBASE_SEASON_START_YEAR", str(now.year if now.month >= 7 else now.year-1))
    league_name = os.getenv("KICKBASE_LEAGUE_NAME", "kickbase 1")
    token = login(os.environ["KICK_USER"], os.environ["KICK_PASS"])
    league = str(get_league_id(token, league_name))
    def get(path):
        return get_json_with_token(BASE_URL + path, token)
    owner = get_username(token)
    ranking = get(f"/leagues/{league}/ranking").get("us", [])
    matches = [r for r in ranking if r.get("n") == owner and r.get("i") is not None]
    if len(matches) != 1:
        raise ValueError("Manager identity not unique")
    uid = str(matches[0]["i"])
    names = {str(r["i"]):r.get("n") for r in ranking if r.get("i") is not None}
    schedule = get("/competitions/1/matchdays")
    days = {}
    for group in schedule.get("it", []):
        for m in group.get("it", []):
            try:
                days.setdefault(int(m["day"]), []).append((timestamp(m["dt"]),str(m["st"])))
            except (KeyError, ValueError, TypeError):
                continue
    completed = {d:min(dt for dt,_ in games) for d,games in days.items()
                 if len(games)==9 and all(st=="2" and dt<=now for dt,st in games)}
    if not completed:
        raise ValueError("No completed matchdays found")
    before = roster(get(f"/leagues/{league}/squad").get("it"))
    raw = get(f"/leagues/{league}/activitiesFeed?max=5000").get("af")
    if not isinstance(raw,list):
        raise ValueError("No activity feed")
    after = roster(get(f"/leagues/{league}/squad").get("it"))
    if set(before)!=set(after):
        raise ValueError("Squad changed during read; retry without trading")
    events, warnings = [], []
    if len(raw)>=5000:
        warnings.append("activity feed may be truncated")
    for e in raw:
        if e.get("t") != 15:
            continue
        x=e.get("data") or {}
        if owner not in (x.get("byr"),x.get("slr")):
            continue
        try:
            dt=timestamp(e["dt"])
            pid=str(x["pi"])
            if not pid or pid=="None" or dt>datetime.now(timezone.utc) or x.get("byr")==x.get("slr"):
                raise ValueError("invalid transfer")
            events.append((dt,pid,x.get("pn") or pid,x.get("byr")==owner))
        except (KeyError, ValueError, TypeError):
            warnings.append("unusable own transfer")
    if len({(e[0],e[1]) for e in events})!=len(events):
        warnings.append("ambiguous same-player transfer times")
    cache=None
    try:
        if Path("player_data_total.db").is_file():
            with sqlite3.connect("file:player_data_total.db?mode=ro",uri=True) as db:
                cache=pd.read_sql_query("SELECT player_id,date,md,p,mv FROM player_data_1d",db)
            cache["player_id"]=cache.player_id.astype(str)
            for col in ("date","md"):
                cache[col]=pd.to_datetime(cache[col],errors="coerce").dt.tz_localize(None)
            for col in ("p","mv"):
                cache[col]=pd.to_numeric(cache[col],errors="coerce")
    except Exception as exc:
        cache=None
        print("Player cache unavailable:",type(exc).__name__)
    path=Path(os.getenv("KICKBASE_MATCHDAY_DB","matchday_history.db"))
    if not path.is_file():
        raise ValueError("Run matchday tracker first")
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS historical_squads (
            league TEXT, season TEXT, manager TEXT, day INTEGER, deadline TEXT,
            captured TEXT, reconstructed_json TEXT, issues_json TEXT,
            teamcenter_json TEXT, lineup_status TEXT, baseline REAL,
            PRIMARY KEY(league,season,manager,day))""")
        db.execute("""CREATE TABLE IF NOT EXISTS manager_names (
            league TEXT, season TEXT, manager TEXT, name TEXT,
            PRIMARY KEY(league,season,manager))""")
        db.executemany("INSERT OR REPLACE INTO manager_names VALUES (?,?,?,?)",
            [(league,season,k,v) for k,v in names.items()])
        db.execute("""CREATE TABLE IF NOT EXISTS historical_expected_players (
            league TEXT, season TEXT, manager TEXT, day INTEGER, player_id TEXT,
            name TEXT, expected REAL, source TEXT, prior_games INTEGER,
            PRIMARY KEY(league,season,manager,day,player_id))""")
        history={}
        print("\n=== HISTORICAL SQUAD BACKFILL ===")
        for day,cutoff in sorted(completed.items()):
            points=db.execute("SELECT points FROM matchday_points WHERE league=? AND season=? AND manager=? AND day=?",
                (league,season,uid,day)).fetchone()
            observed=points[0] if points else None
            members,issues=reconstruct(after,events,owner,cutoff)
            issues=warnings+issues
            if events and cutoff < min(e[0] for e in events):
                issues.append("deadline predates earliest available own transfer")
            prior=db.execute("SELECT teamcenter_json FROM historical_squads WHERE league=? AND season=? AND manager=? AND day=?", (league,season,uid,day)).fetchone()
            data=None
            try:
                data=json.loads(prior[0]) if prior and prior[0] else get(f"/leagues/{league}/users/{uid}/teamcenter?dayNumber={day}")
            except Exception as exc:
                print(f"ST {day}: teamcenter unavailable ({type(exc).__name__})")
            status="unverified"
            lineup=[]
            if isinstance(data,dict):
                users=data.get("us") or []
                own=[u for u in users if str(u.get("i"))==uid]
                lp=data.get("lp") or []
                if len(own)==1 and isinstance(own[0].get("lp"),list):
                    official=[str(p) for p in own[0]["lp"] if p not in (None,0,"0","")]
                    details_by_id={str(p.get("i") or p.get("pi")):p for p in lp if isinstance(p,dict)}
                    api_points=own[0].get("mdp")
                    if official and len(official)<=11 and len(set(official))==len(official):
                        lineup=[(pid,details_by_id.get(pid,{})) for pid in official]
                        if type(api_points) is int and observed==api_points:
                            status="api_manager_ids_verified"
                            if set(official)!=set(details_by_id):
                                issues.append("teamcenter detail IDs differ; use manager-specific IDs")
                            if not set(official).issubset(members):
                                issues.append("transfer reconstruction incomplete")
                        else:
                            status="api_manager_points_unverified"
                    elif not official:
                        status="api_lineup_unavailable"
                print(f"ST {day}: lineup={status}")
            details=[]
            for pid,name in sorted(members.items(),key=lambda x:x[1]):
                avg,mv,n=player_metrics(cache,pid,cutoff,season)
                details.append({"player_id":pid,"name":name,"prior_last5":avg,"prior_market_value":mv,"prior_games":n})
            baseline=None
            if status=="api_manager_ids_verified":
                estimates=[(pid,p,*expected_player(cache,pid,cutoff,season,get,history)) for pid,p in lineup]
                known=[v for _,_,v,_,_ in estimates if v is not None]
                fallback=round(max(0,sum(known)/len(known))*0.5,1) if known else 40.0
                vals=[]
                db.execute("DELETE FROM historical_expected_players WHERE league=? AND season=? AND manager=? AND day=?",(league,season,uid,day))
                for pid,p,value,source,n in estimates:
                    if value is None:
                        value,source=fallback,"fallback_half_lineup_mean" if known else "fallback_fixed_40"
                    name=p.get("n") or p.get("ln") or pid
                    vals.append(value)
                    db.execute("INSERT INTO historical_expected_players VALUES (?,?,?,?,?,?,?,?,?)",
                        (league,season,uid,day,pid,name,value,source,n))
                    if source!="local_last5":
                        print(f"  Expected fallback: {name}: {value} ({source}, {n} games)")
                baseline=round(sum(vals),1)
                if len(lineup)<11:
                    issues.append("incomplete lineup; unfilled slots contribute zero before any league penalties")
            db.execute("INSERT OR REPLACE INTO historical_squads VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (league,season,uid,day,cutoff.isoformat(),now.isoformat(),
                 json.dumps(details,ensure_ascii=False),json.dumps(issues),
                 json.dumps(data,ensure_ascii=False) if data is not None else None,status,baseline))
            print(f"ST {day}: {len(members)} reconstructed players; actual={observed}; retrospective baseline={baseline}; issues={len(issues)}")
            print("  Squad:",", ".join(x["name"] for x in details))
            if lineup:
                print("  API lineup:",", ".join(str(p.get("n") or p.get("ln") or pid) for pid,p in lineup))
            if issues:
                print("  Warnings:", "; ".join(issues))
        print("\n=== MANAGER MATCHDAY HISTORY (NAMES) ===")
        print(pd.read_sql_query("""SELECT p.day,COALESCE(n.name,p.manager) AS manager,p.points
            FROM matchday_points p LEFT JOIN manager_names n
            ON n.league=p.league AND n.season=p.season AND n.manager=p.manager
            WHERE p.league=? AND p.season=? ORDER BY p.day,p.points DESC""",db,params=(league,season)).to_string(index=False))
        print("\n=== HISTORICAL LINEUP COMPARISON ===")
        print(pd.read_sql_query("""SELECT h.day,h.lineup_status,h.baseline,p.points AS actual,
            p.points-h.baseline AS error FROM historical_squads h LEFT JOIN matchday_points p
            ON p.league=h.league AND p.season=h.season AND p.manager=h.manager AND p.day=h.day
            WHERE h.league=? AND h.season=? AND h.manager=? ORDER BY h.day""",db,params=(league,season,uid)).to_string(index=False))
    print("Historical rosters are estimates, not locked lineups. Cached baselines are retrospective and not archived forecasts.")

if __name__=="__main__":
    main()
