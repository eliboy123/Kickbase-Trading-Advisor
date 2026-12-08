"""Refresh only current league players; retain all previous training history."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import sqlite3
import pandas as pd
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.player import get_player_market_value, get_player_performance

DB = "player_data_total.db"

def market_date():
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    return now.date() if (now.hour, now.minute) >= (22, 1) else now.date()-timedelta(days=1)

def relevant_ids(own, market, opponent_rows):
    return {str(p["i"]) for p in own} | {str(p["i"]) for p in market} | {str(p["player_id"]) for p in opponent_rows}

def training_snapshot(reset=False):
    """Keep broad training data stable between daily league refreshes."""
    with sqlite3.connect(DB) as con:
        if reset:
            con.execute("DROP TABLE IF EXISTS player_training_1d")
        con.execute("CREATE TABLE IF NOT EXISTS player_training_1d AS SELECT * FROM player_data_1d")
        con.commit()
        return pd.read_sql("SELECT * FROM player_training_1d", con)

def refresh_relevant(token, ids, old, force=False):
    ids = sorted(set(map(str, ids)))
    old = old.copy()
    if not old.empty:
        old["player_id"] = old["player_id"].astype(str)
        for col in ("date","md"):
            old[col] = pd.to_datetime(old[col], format="mixed", errors="coerce").dt.strftime("%Y-%m-%d")
        for col in ("team_id","t1","t2"):
            if col in old:
                old[col] = old[col].map(lambda v: None if pd.isna(v) else str(v).removesuffix(".0"))
    if not ids:
        raise ValueError("No current league players; refusing to refresh")
    expected = market_date()
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    # Matchday API exposes finished status and team IDs; update performance
    # only for clubs that played a newly finished match, not all players daily.
    markers = None
    try:
        games = get_json_with_token(f"{BASE_URL}/competitions/1/matchdays", token)
        markers = {}
        for day in games["it"]:
            for match in day["it"]:
                if match.get("st") != 2 or not match.get("dt"):
                    continue
                played = datetime.fromisoformat(match["dt"].replace("Z","+00:00"))
                if not played.tzinfo or played > now:
                    continue
                for team in (match.get("t1"), match.get("t2")):
                    if team is not None:
                        key = str(team)
                        if key not in markers or played > markers[key]:
                            markers[key] = played
    except Exception:
        markers = None
    with sqlite3.connect(DB) as con:
        con.execute("CREATE TABLE IF NOT EXISTS league_refresh_meta (player_id TEXT PRIMARY KEY, match_marker TEXT, market_checked TEXT)")
        meta = {str(p):(m,c) for p,m,c in con.execute("SELECT player_id, match_marker, market_checked FROM league_refresh_meta")}
    grouped = {str(k):g.copy() for k,g in old.groupby(old["player_id"].astype(str))} if not old.empty else {}
    perf_cols = ["md","date","p","mp","ppm","t1","t2","t1g","t2g","won","k"]
    print(f"Relevant league players: {len(ids)}; target market date: {expected}", flush=True)

    def update(pid):
        previous = grouped.get(pid, pd.DataFrame())
        detail = get_json_with_token(f"{BASE_URL}/competitions/1/players/{pid}", token)
        live_mv = pd.to_numeric(detail.get("mv"), errors="coerce")
        if pd.isna(live_mv) or live_mv <= 0:
            raise ValueError("Missing live market value")
        prev_mv = previous[previous["mv"].notna()].sort_values("date") if not previous.empty else previous
        old_date = pd.to_datetime(prev_mv["date"].iloc[-1]).date() if not prev_mv.empty else None
        old_mv = prev_mv["mv"].iloc[-1] if not prev_mv.empty else None
        last_match, last_market = meta.get(pid, (None, None))
        match = markers.get(str(detail.get("tid"))) if markers is not None else None
        match_marker = match.isoformat() if match is not None else ("none" if markers is not None else None)
        # Bootstrap once from the previous complete refresh if its market history
        # dates are newer than the last elapsed matchday and performance exists.
        if pid not in meta and old_date is not None and match_marker not in (None,"none"):
            if old_date > datetime.fromisoformat(match_marker).astimezone(ZoneInfo("Europe/Berlin")).date() and previous["p"].notna().any():
                last_match = match_marker
        # If today's published history already matches live MV, no history request.
        # 500k players may have sparse history, so a prior same-day check is enough.
        history_needed = force or prev_mv.empty or old_mv != live_mv or (
            old_date < expected and last_market != str(expected))
        perf_needed = force or previous.empty or (match_marker is not None and last_match != match_marker)
        if not history_needed and not perf_needed:
            warning = None if old_date is not None and old_date >= expected and old_mv == live_mv else "History not current or sparse"
            return pid, None, live_mv, last_match, last_market, old_date, warning
        if history_needed:
            mv = pd.DataFrame(get_player_market_value(token, 1, pid, 365))
        else:
            mv = prev_mv[["date","mv"]].copy()
        if mv.empty:
            return pid, None, live_mv, last_match, last_market, old_date, "No published market history"
        mv["date"] = pd.to_datetime(mv["date"]).astype("datetime64[us]")
        mv = mv.sort_values("date").drop_duplicates("date", keep="last")
        newest = mv.iloc[-1]
        new_date = newest["date"].date()
        if perf_needed:
            perf = pd.DataFrame(get_player_performance(token, 1, pid, 50, detail.get("tid")))
        else:
            perf = previous.reindex(columns=perf_cols).dropna(subset=["md"]).drop_duplicates("md", keep="last")
            perf["date"] = perf["md"]
        if not perf.empty:
            perf["date"] = pd.to_datetime(perf["date"]).astype("datetime64[us]")
            perf = perf.sort_values("date").drop_duplicates("date", keep="last")
            merged = pd.merge_asof(mv, perf, on="date", direction="backward")
            merged = pd.concat([merged, perf[perf["date"] > newest["date"]]], ignore_index=True)
        else:
            merged = mv.copy()
        for col in perf_cols:
            if col not in merged:
                merged[col] = None
        for field, key in {"player_id":"i","team_id":"tid","team_name":"tn","first_name":"fn","last_name":"ln","position":"pos"}.items():
            value = detail.get(key)
            if value is None and not previous.empty:
                value = previous[field].iloc[-1]
            merged[field] = pid if field == "player_id" else value
        merged["competition_id"] = 1
        merged["k"] = merged["k"].map(lambda x: ",".join(map(str,x)) if isinstance(x,list) else x)
        # Keep older historical rows outside the returned history window.
        if not previous.empty:
            older = previous[pd.to_datetime(previous["date"]) < mv["date"].min()]
            merged = pd.concat([older, merged], ignore_index=True)
        checked = str(expected) if newest["mv"] == live_mv and (new_date >= expected or live_mv == 500000) else last_market
        warning = None if newest["mv"] == live_mv and new_date >= expected else "History not current or sparse"
        return pid, merged, live_mv, match_marker if perf_needed and match_marker is not None else last_match, checked, new_date, warning

    results = []
    def safe(pid):
        try:
            return update(pid)
        except Exception as exc:
            return pid, None, None, None, None, None, type(exc).__name__
    with ThreadPoolExecutor(max_workers=4) as executor:
        for i, result in enumerate(executor.map(safe, ids), 1):
            results.append(result)
            if i % 20 == 0 or i == len(ids):
                print(f"Relevant refresh: {i}/{len(ids)}", flush=True)
    updated = {p for p,frame,*_ in results if frame is not None}
    if updated:
        frames = [old[~old["player_id"].astype(str).isin(updated)]] if not old.empty else []
        frames.extend(frame for _,frame,*_ in results if frame is not None)
        combined = pd.concat(frames, ignore_index=True)
        combined["player_id"] = combined["player_id"].astype(str)
        for col in ("date","md"):
            combined[col] = pd.to_datetime(combined[col], format="mixed", errors="coerce").dt.strftime("%Y-%m-%d")
        for col in ("team_id","t1","t2"):
            combined[col] = combined[col].map(lambda v: None if pd.isna(v) else str(v).removesuffix(".0"))
        combined = combined.drop_duplicates(["player_id","date"], keep="last")
        with sqlite3.connect(DB) as con:
            combined.to_sql("league_refresh_stage", con, if_exists="replace", index=False)
            con.execute("BEGIN IMMEDIATE")
            con.execute("DROP TABLE IF EXISTS player_data_1d")
            con.execute("ALTER TABLE league_refresh_stage RENAME TO player_data_1d")
            con.commit()
    else:
        combined = old
    with sqlite3.connect(DB) as con:
        con.executemany("INSERT OR REPLACE INTO league_refresh_meta VALUES (?,?,?)",
                        [(p,m,c) for p,frame,live,m,c,d,w in results if live is not None and (frame is not None or w is None)])
        con.commit()
    # Only use forecasts where actual dated history matches the live market value.
    valid = {p for p,frame,live,m,c,d,w in results if live is not None and d is not None and d >= expected and w is None}
    live_values = {p:live for p,frame,live,m,c,d,w in results if live is not None}
    print(f"League history rows refreshed for {len(updated)} players; current forecast inputs {len(valid)}/{len(ids)}", flush=True)
    warnings = [(p,w) for p,frame,live,m,c,d,w in results if w]
    if warnings:
        print("History coverage warnings (player ID, reason):", warnings, flush=True)
    return combined, valid, live_values
