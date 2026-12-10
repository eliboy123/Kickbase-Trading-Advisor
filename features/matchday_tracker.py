"""Read-only matchday archive; no transfers or lineup changes."""
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.user import get_username

import math

def _forecast(model, baseline, history):
    if model == "raw" or not history:
        return baseline
    rows = history[-3:] if model == "recent3" else history
    total = sum(b for _, b, _ in rows)
    actual = sum(y for _, _, y in rows)
    if model == "additive":
        return baseline + (actual-total)/len(rows)
    if total <= 0:
        return baseline
    if model == "shrink":
        prior = 2*total/len(rows)
        return baseline*(actual+prior)/(total+prior)
    return baseline*actual/total

def run_point_calibration(conn, key, completed, get, stamp, days):
    models = ("raw","ratio","recent3","additive","shrink")
    conn.execute("""CREATE TABLE IF NOT EXISTS point_forecasts (
        league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
        baseline REAL, model TEXT, expected REAL, selected INTEGER,
        training_rounds INTEGER, PRIMARY KEY(league,season,manager,day,captured,model))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS verified_snapshot_results (
        league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
        status TEXT, PRIMARY KEY(league,season,manager,day,captured))""")
    snapshots = conn.execute("""SELECT s.day,s.captured,s.baseline,s.lineup_json,p.points
        FROM lineup_snapshots s LEFT JOIN matchday_points p
        ON p.league=s.league AND p.season=s.season AND p.manager=s.manager AND p.day=s.day
        WHERE s.league=? AND s.season=? AND s.manager=? AND s.captured<s.deadline
        ORDER BY s.day,s.captured""",key).fetchall()
    history = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_squads'").fetchone():
        for d,b,y in conn.execute("""SELECT h.day,h.baseline,p.points FROM historical_squads h
            JOIN matchday_points p ON p.league=h.league AND p.season=h.season AND p.manager=h.manager AND p.day=h.day
            WHERE h.league=? AND h.season=? AND h.manager=? AND h.lineup_status='api_manager_ids_verified'""",key):
            if d in completed and b is not None and math.isfinite(b) and b>0:
                history[d]=(d,b,y)
    latest={}
    for row in snapshots:
        latest[row[0]]=row
    for d,captured,b,raw,y in latest.values():
        if d not in completed or y is None or b is None or not math.isfinite(b) or b<=0:
            continue
        saved=conn.execute("SELECT status FROM verified_snapshot_results WHERE league=? AND season=? AND manager=? AND day=? AND captured=?",(*key,d,captured)).fetchone()
        status=saved[0] if saved else None
        if status is None:
            try:
                payload=get(f"/leagues/{key[0]}/users/{key[2]}/teamcenter?dayNumber={d}")
                own=[u for u in payload.get("us",[]) if str(u.get("i"))==key[2]]
                official=[str(p) for p in own[0]["lp"] if p not in (None,0,"0","")] if len(own)==1 else []
                selected=[str(p["player_id"]) for p in json.loads(raw)]
                if not official or len(own)!=1 or own[0].get("mdp")!=y:
                    continue
                status="verified" if len(official)==len(selected)==11 and len(set(selected))==11 and set(official)==set(selected) else "different_lineup"
                conn.execute("INSERT OR REPLACE INTO verified_snapshot_results VALUES (?,?,?,?,?,?)",(*key,d,captured,status))
            except Exception:
                continue
        if status=="verified":
            history[d]=(d,b,y)
    ordered=sorted(history.values())
    def prior_for(target):
        # Exclude rounds not fully finished before target kickoff, including postponements.
        target_games=days.get(target,[])
        if not target_games:
            return []
        cutoff=min(dt for dt,_ in target_games)
        return [r for r in ordered if r[0]<target and days.get(r[0]) and
                max(dt for dt,_ in days[r[0]]) < cutoff and
                (cutoff-max(dt for dt,_ in days[r[0]])).total_seconds()>=10800]
    errors={m:[] for m in models}
    for d,b,y in ordered:
        prior=prior_for(d)
        if len(prior)<4:
            continue
        for m in models:
            errors[m].append(abs(y-_forecast(m,b,prior)))
    scores={m:sum(v)/len(v) for m,v in errors.items() if v}
    print("\n=== POINT MODEL WALK-FORWARD ===")
    print(pd.DataFrame([{"model":m,"test_rounds":len(errors[m]),"MAE":round(scores[m],2) if m in scores else None} for m in models]).to_string(index=False))
    print("Retrospective baselines and verified archived lineups; model selection scores are not an independent holdout.")
    for d,captured,b,raw,y in latest.values():
        if d in completed or captured!=stamp or b is None or not math.isfinite(b):
            continue
        prior=prior_for(d)
        # Re-evaluate candidate models only using rounds preceding the forecast.
        eligible={m:[] for m in models}
        for td,tb,ty in prior:
            h=prior_for(td)
            if len(h)>=4:
                for m in models:
                    eligible[m].append(abs(ty-_forecast(m,tb,h)))
        chosen=min(models,key=lambda m:sum(eligible[m])/len(eligible[m])) if len(eligible["raw"])>=4 else ("ratio" if len(prior)>=4 else "raw")
        print(f"\n=== CALIBRATED MATCHDAY FORECAST ===\nST {d}: baseline={b}; selected={chosen}; training_rounds={len(prior)}")
        for m in models:
            pred=round(_forecast(m,b,prior),1)
            conn.execute("INSERT OR IGNORE INTO point_forecasts VALUES (?,?,?,?,?,?,?,?,?,?)",(*key,d,captured,b,m,pred,int(m==chosen),len(prior)))
            print(f"{m}: {pred}"+(" [selected]" if m==chosen else ""))
    print("\n=== ARCHIVED CALIBRATED FORECAST RESULTS ===")
    print(pd.read_sql_query("""SELECT f.day,f.model,f.expected,p.points AS actual,
        p.points-f.expected AS error FROM point_forecasts f
        JOIN verified_snapshot_results v ON v.league=f.league AND v.season=f.season AND v.manager=f.manager AND v.day=f.day AND v.captured=f.captured AND v.status='verified'
        JOIN matchday_points p ON p.league=f.league AND p.season=f.season AND p.manager=f.manager AND p.day=f.day
        WHERE f.league=? AND f.season=? AND f.manager=? AND f.selected=1
        ORDER BY f.day""",conn,params=key).to_string(index=False))

def run_matchday_tracker(token, league_id, competition_id, squad_df, actual_df=None, season_key=None, market_df=None):
    now = datetime.now(timezone.utc)
    season = season_key or str(now.year if now.month >= 7 else now.year - 1)
    db = Path(os.getenv("KICKBASE_MATCHDAY_DB", "matchday_history.db"))
    db.parent.mkdir(parents=True, exist_ok=True)
    def get(path):
        return get_json_with_token(BASE_URL + path, token)
    def ranking(data):
        rows = data.get("us")
        if not isinstance(rows, list) or not rows:
            raise ValueError("Missing ranking users")
        return rows
    overall = ranking(get(f"/leagues/{league_id}/ranking"))
    owner = get_username(token)
    own = [r for r in overall if r.get("n") == owner and r.get("i") is not None]
    if len(own) != 1:
        raise ValueError("Cannot identify unique manager")
    uid = str(own[0]["i"])
    print("\n=== LEAGUE STANDINGS ===")
    print(pd.DataFrame([{"manager": r.get("n"), "season_points": r.get("sp")} for r in overall]).sort_values("season_points", ascending=False).to_string(index=False))
    schedule = get(f"/competitions/{competition_id}/matchdays")
    days = {}
    for group in schedule.get("it", []):
        for match in group.get("it", []):
            try:
                day = int(match["day"])
                date = datetime.fromisoformat(match["dt"].replace("Z", "+00:00"))
                if date.tzinfo is None:
                    continue
                days.setdefault(day, []).append((date, match.get("st")))
            except (KeyError, ValueError, TypeError):
                continue
    if not days:
        raise ValueError("No verifiable matchday schedule")
    completed = [d for d, games in days.items() if len(games) == 9 and all(str(st) == "2" and dt <= now for dt, st in games)]
    upcoming = sorted((min(dt for dt, _ in games), d) for d, games in days.items() if len(games) == 9 and all(dt > now and str(st) == "0" for dt, st in games))
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS lineup_snapshots (
          league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
          deadline TEXT, squad_json TEXT, lineup_json TEXT, baseline REAL,
          PRIMARY KEY (league, season, manager, day, captured)
        );
        CREATE TABLE IF NOT EXISTS matchday_points (
          league TEXT, season TEXT, manager TEXT, day INTEGER, points INTEGER,
          captured TEXT, PRIMARY KEY (league, season, manager, day)
        );
        """)
        key = (str(league_id), season, uid)
        stamp = now.isoformat()
        individual_lineup = None
        individual_day = None
        individual_deadline = None
        if upcoming and actual_df is not None:
            deadline, day = upcoming[0]
            # Do not archive next round while a prior round is still underway.
            active = any(min(dt for dt, _ in games) <= now and d not in completed for d, games in days.items())
            if not active and 0 < len(actual_df) <= 11 and actual_df["player_id"].astype(str).is_unique:
                points = pd.to_numeric(actual_df.get("last5_avg_points", pd.Series(index=actual_df.index, dtype=float)), errors="coerce")
                import numpy as np
                points = points.replace([np.inf, -np.inf], np.nan)
                known = points.dropna()
                fallback = round(max(0.0, float(known.mean())) * 0.5, 1) if len(known) else 40.0
                archived_lineup = actual_df.copy()
                archived_lineup["expected_points"] = points.fillna(fallback)
                archived_lineup["expected_source"] = ["local_last5" if pd.notna(p) else ("fallback_half_lineup_mean" if len(known) else "fallback_fixed_40") for p in points]
                baseline = round(float(archived_lineup["expected_points"].sum()), 1)
                individual_lineup = archived_lineup
                individual_day = day
                individual_deadline = deadline
                print(f"Expected points: {len(known)}/{len(points)} players with observed last5; {points.isna().sum()} estimated; {11-len(points)} vacant slots")
                conn.execute("INSERT OR IGNORE INTO lineup_snapshots VALUES (?,?,?,?,?,?,?,?,?)",
                    (*key, day, stamp, deadline.isoformat(), squad_df.to_json(orient="records"), archived_lineup.to_json(orient="records"), baseline))
                print(f"\n=== MY MATCHDAY SQUAD ARCHIVE ===\nST {day}: saved {len(actual_df)} selected players before kickoff; baseline={baseline}")
        # Historical points are only accepted from explicitly matchday-specific mdp,
        # never from season totals. Unknown schema is reported, not guessed.
        for day in sorted(completed):
            if conn.execute("SELECT 1 FROM matchday_points WHERE league=? AND season=? AND manager=? AND day=?", (*key, day)).fetchone() and day < max(completed)-1:
                continue
            try:
                response = get(f"/leagues/{league_id}/ranking?dayNumber={day}")
                rows = ranking(response)
                for row in rows:
                    points = row.get("mdp")
                    mid = row.get("i")
                    if mid is not None and type(points) is int:
                        conn.execute("INSERT OR REPLACE INTO matchday_points VALUES (?,?,?,?,?,?)",
                            (str(league_id), season, str(mid), day, points, stamp))
                if not any(str(r.get("i")) == uid and type(r.get("mdp")) is int for r in rows):
                    print(f"ST {day}: matchday points field not verified; available fields: {sorted(rows[0].keys())}")
            except Exception as exc:
                print(f"ST {day}: ranking unavailable ({type(exc).__name__})")
        run_point_calibration(conn, key, completed, get, stamp, days)
        try:
            from features.individual_points import run_individual_model
            run_individual_model(conn,key,completed,get,stamp,schedule,competition_id,individual_lineup,individual_day,individual_deadline,squad_df,market_df)
        except Exception as exc:
            print(f"Individual points model unavailable: {type(exc).__name__}: {exc}")
        print("\n=== MY EXPECTED VS ACTUAL POINTS ===")
        report = conn.execute("""
        SELECT s.day, s.captured, s.baseline, p.points,
               p.points-s.baseline AS error
        FROM lineup_snapshots s LEFT JOIN matchday_points p
        ON p.league=s.league AND p.season=s.season AND p.manager=s.manager AND p.day=s.day
        WHERE s.league=? AND s.season=? AND s.manager=?
        AND s.captured=(SELECT MAX(t.captured) FROM lineup_snapshots t
          WHERE t.league=s.league AND t.season=s.season AND t.manager=s.manager AND t.day=s.day
          AND t.captured<t.deadline)
        ORDER BY s.day
        """,key).fetchall()
        print(pd.DataFrame(report, columns=["matchday","snapshot_utc","last5_baseline","actual","error"]).to_string(index=False))
        print("\n=== MANAGER MATCHDAY HISTORY ===")
        print(pd.read_sql_query("SELECT day,manager,points FROM matchday_points WHERE league=? AND season=? ORDER BY day,points DESC",conn,params=key[:2]).to_string(index=False))
        print("\n=== POINT PREDICTION ACCURACY ===")
        errors = [abs(r[4]) for r in report if r[4] is not None]
        print(f"Matched rounds: {len(errors)}; baseline MAE: {sum(errors)/len(errors) if errors else 'unavailable'}")
        print("Baseline sums last-five averages and labeled fallback estimates; empty slots count zero before penalties. Last pre-kickoff snapshot is not a verified locked lineup.")
