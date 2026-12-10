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
        print("\n=== HISTORICAL SQUAD BACKFILL ===")
        for day,cutoff in sorted(completed.items()):
            points=db.execute("SELECT points FROM matchday_points WHERE league=? AND season=? AND manager=? AND day=?",
                (league,season,uid,day)).fetchone()
            observed=points[0] if points else None
            members,issues=reconstruct(after,events,owner,cutoff)
            issues=warnings+issues
            data=None
            try:
                data=get(f"/leagues/{league}/users/{uid}/teamcenter?dayNumber={day}")
            except Exception as exc:
                print(f"ST {day}: teamcenter unavailable ({type(exc).__name__})")
            status="unverified"
            lineup=[]
            if isinstance(data,dict):
                lp=data.get("lp")
                if isinstance(lp,list) and 0<len(lp)<=11 and all(isinstance(p,dict) for p in lp):
                    ids=[str(p.get("i") or p.get("pi") or "") for p in lp]
                    scores=[p.get("p") for p in lp]
                    if all(ids) and len(set(ids))==len(ids):
                        # Sum agreement is a cross-check, not proof of locked lineup.
                        if observed is not None and all(type(p) is int for p in scores) and sum(scores)==observed:
                            status="api_lineup_points_reconciled"
                        else:
                            status="api_lineup_unreconciled"
                        lineup=list(zip(ids,lp))
                print(f"ST {day}: teamcenter keys={sorted(data.keys())}; lineup={status}")
            details=[]
            for pid,name in sorted(members.items(),key=lambda x:x[1]):
                avg,mv,n=player_metrics(cache,pid,cutoff,season)
                details.append({"player_id":pid,"name":name,"prior_last5":avg,"prior_market_value":mv,"prior_games":n})
            baseline=None
            if status=="api_lineup_points_reconciled" and len(lineup)==11:
                vals=[player_metrics(cache,pid,cutoff,season)[0] for pid,_ in lineup]
                if all(v is not None for v in vals):
                    baseline=round(sum(vals),1)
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
