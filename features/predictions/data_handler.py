from kickbase_api.player import (
    get_all_players,
    get_player_info,
    get_player_market_value,
    get_player_performance,
)
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import concurrent.futures
import pandas as pd
import sqlite3

def create_player_data_table():
    """Create the player_data_1d table in the SQLite database if it doesn't exist"""

    conn = sqlite3.connect("player_data_total.db")
    cursor = conn.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS player_data_1d (
        player_id INTEGER,
        team_id INTEGER,
        team_name TEXT,
        first_name TEXT,
        last_name TEXT,
        position TEXT,
        md DATE,
        date DATE,
        p REAL,
        mp INTEGER,
        ppm REAL,
        t1 INTEGER,
        t2 INTEGER,
        t1g INTEGER,
        t2g INTEGER,
        won INTEGER,
        k TEXT,
        mv REAL
    );
    """)

    conn.commit()

def check_if_data_reload_needed():
    """Refresh once per market-value day; allow explicit manual refresh."""
    import os
    if os.getenv("KICK_FORCE_RELOAD") == "1":
        print("Manual historical data refresh requested.")
        return True
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    expected = now.date() if (now.hour, now.minute) >= (22, 15) else now.date() - timedelta(days=1)
    try:
        with sqlite3.connect("player_data_total.db") as conn:
            row = conn.execute("""
                SELECT SUBSTR(date, 1, 10), COUNT(DISTINCT player_id)
                FROM player_data_1d WHERE mv IS NOT NULL
                GROUP BY SUBSTR(date, 1, 10)
                HAVING COUNT(DISTINCT player_id) >= 100
                ORDER BY 1 DESC LIMIT 1
            """).fetchone()
        if row and datetime.fromisoformat(row[0]).date() >= expected:
            print(f"Historical cache current: {row[0]}, {row[1]} players. Skipping reload.")
            return False
    except (sqlite3.Error, ValueError, TypeError) as exc:
        print(f"Historical cache check failed: {type(exc).__name__}")
    print("Data reload needed, this takes a few minutes...")
    return True


def save_player_data_to_db(token, competition_ids, last_mv_values, last_pfm_values, reload_data):
    """Fetch player data and save to SQLite database if reload_data is needed"""

    if reload_data:
        # Save completed player requests to a local, resumable refresh cache.
        # A failed run leaves the previous complete training table untouched.
        import os
        import json
        from pathlib import Path
        now = datetime.now(ZoneInfo('Europe/Berlin'))
        cycle = now.date() if (now.hour, now.minute) >= (22, 15) else now.date() - timedelta(days=1)
        account = __import__('hashlib').sha256(os.getenv('KICK_USER', '').encode()).hexdigest()[:16]
        checkpoint = Path('runs') / '.history-cache' / account / str(cycle)
        checkpoint.mkdir(parents=True, exist_ok=True, mode=0o700)
        all_competitions_dfs = []

        for competition_id in competition_ids:
            players = get_all_players(token, competition_id)

            def process_player(player_id):
                key = checkpoint / f'{int(competition_id)}-{int(player_id)}-{int(last_mv_values)}-{int(last_pfm_values)}.json'
                try:
                    cached = json.loads(key.read_text())
                except (OSError, ValueError):
                    cached = None
                if cached is None:
                    player_info = get_player_info(token, competition_id, player_id)
                    mv_rows = get_player_market_value(token, competition_id, player_id, last_mv_values)
                    performance_rows = get_player_performance(token, competition_id, player_id, last_pfm_values, player_info['team_id'])
                    cached = [player_info, mv_rows, performance_rows]
                    tmp = key.with_suffix('.tmp')
                    tmp.write_text(json.dumps(cached))
                    os.replace(tmp, key)
                player_info, mv_rows, performance_rows = cached
                player_team_id = player_info['team_id']
                player_df = pd.DataFrame([player_info])

                # Market Value
                mv_df = pd.DataFrame(mv_rows)
                if not mv_df.empty:
                    mv_df["date"] = pd.to_datetime(mv_df["date"])
                    mv_df = mv_df.sort_values("date")

                # Special case for players with 500k market value and no change, manually add them
                #if (mv_df["date"].max() < pd.Timestamp(datetime.now(ZoneInfo("Europe/Berlin")).date())) and mv_df["mv"].iloc[-1] == 500_000:
                #    print("Testing special case")
                #    last_row = mv_df.iloc[-1].copy()
                #    last_row["date"] = pd.Timestamp(datetime.now(ZoneInfo("Europe/Berlin")).date())
                #    mv_df = pd.concat([mv_df, pd.DataFrame([last_row])], ignore_index=True)

                # Performance
                p_df = pd.DataFrame(performance_rows)
                if not p_df.empty:
                    p_df["date"] = pd.to_datetime(p_df["date"])
                    p_df = p_df.sort_values("date")
                else:
                    p_df = pd.DataFrame({"date": pd.to_datetime([])})

                # Ensure date columns are in datetime64[us] format, see problem #6
                p_df["date"] = p_df["date"].astype("datetime64[us]")

                # Merge DataFrames
                merged_df = (
                    pd.merge_asof(mv_df, p_df, on="date", direction="backward")
                    if not mv_df.empty else pd.DataFrame()
                )

                # Get p_df values where p_df.date > max(mv_df.date) and append to merged_df
                if not p_df.empty and not mv_df.empty:
                    max_mv_date = mv_df["date"].max()
                    additional_p_df = p_df[p_df["date"] > max_mv_date]
                    merged_df = pd.concat([merged_df, additional_p_df], ignore_index=True) 

                if not merged_df.empty:
                    merged_df = player_df.merge(merged_df, how="cross")
                    merged_df["competition_id"] = competition_id

                return merged_df

            # Use ThreadPoolExecutor to parallelize player fetching
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                comp_dfs = []
                for i, frame in enumerate(executor.map(process_player, players), 1):
                    comp_dfs.append(frame)
                    if i % 25 == 0 or i == len(players):
                        print(f'Maintenance refresh: {i}/{len(players)}', flush=True)
            
            comp_final_df = pd.concat(
                [df.dropna(how="all", axis=1) for df in comp_dfs if df is not None and not df.empty],
                ignore_index=True
            )

            all_competitions_dfs.append(comp_final_df)

        # Combine all competitions
        final_df = pd.concat(all_competitions_dfs, ignore_index=True)

        # Convert k column to string
        final_df["k"] = final_df["k"].apply(
            lambda x: ",".join(map(str, x)) if isinstance(x, list) else (None if x is None else str(x))
        )

        # Save to SQLite
        with sqlite3.connect("player_data_total.db") as conn:
            final_df.to_sql("player_data_1d_refresh", conn, if_exists="replace", index=False)
            if final_df.empty or final_df["player_id"].nunique() < 100:
                raise RuntimeError("Historical refresh incomplete; previous data retained")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TABLE IF EXISTS player_data_1d")
            conn.execute("ALTER TABLE player_data_1d_refresh RENAME TO player_data_1d")
            conn.commit()
        # Only discard checkpoints after successful database replacement.
        import shutil
        shutil.rmtree(checkpoint, ignore_errors=True)

def load_player_data_from_db():
    """Load player data from SQLite database into a dataframe"""
    
    conn = sqlite3.connect("player_data_total.db")
    df = pd.read_sql("SELECT * FROM player_data_1d", conn)
    conn.close()

    return df
