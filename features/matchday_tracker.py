"""Read-only matchday archive; no transfers or lineup changes."""
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.user import get_username

def run_matchday_tracker(token, league_id, competition_id, squad_df, actual_df=None, season_key=None):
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
