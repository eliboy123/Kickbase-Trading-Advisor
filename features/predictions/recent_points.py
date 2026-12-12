"""Separate performance from availability using verified finished league fixtures."""
from collections import defaultdict
import pandas as pd
import numpy as np

RECENT_AVERAGES = ["last5_appearances_avg", "last5_matchdays_avg", "last5_weighted_avg"]
RECENT_COLUMNS = RECENT_AVERAGES + ["last5_appearances_recorded", "last5_matchdays_known", "last5_matchdays_target"]

def ident(value):
    if isinstance(value, dict):
        value = value.get("i")
    if value is None or pd.isna(value):
        return ""
    return str(value).removesuffix(".0")

def recent_point_averages(player_df, schedule, season_start="2026-08-01", last_games=5, now=None):
    """Matchdays: latest finished league fixtures of the player's current team.
    Missing performance rows/unknown minutes are not invented as zero.
    A verified zero-minute row with no points is a zero; positive minutes
    are an appearance even when points are zero or negative.
    A partially covered matchday window has no average, only coverage.
    """
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    now = now.tz_localize("UTC") if now.tzinfo is None else now.tz_convert("UTC")
    start = pd.Timestamp(season_start, tz="UTC")
    finished = defaultdict(set)
    all_dates = set()
    for group in (schedule or {}).get("it", []):
        for match in group.get("it", []):
            if str(match.get("st")) != "2":
                continue
            kickoff = pd.to_datetime(match.get("dt"), errors="coerce", utc=True)
            if pd.isna(kickoff) or not start <= kickoff <= now:
                continue
            date = kickoff.date()
            home, away = ident(match.get("t1")), ident(match.get("t2"))
            if not home or not away:
                continue
            all_dates.add(date)
            for team in (home, away):
                finished[team].add(date)
    result = []
    data = player_df.reindex(columns=["player_id", "team_id", "md", "date", "p", "mp"]).copy()
    data["player_id"] = data["player_id"].map(ident)
    data["md"] = pd.to_datetime(data["md"], format="mixed", errors="coerce", utc=True).dt.date
    data["date"] = pd.to_datetime(data["date"], format="mixed", errors="coerce", utc=True)
    data["p"] = pd.to_numeric(data["p"], errors="coerce").replace([np.inf, -np.inf], np.nan)
    data["mp"] = pd.to_numeric(data["mp"], errors="coerce").replace([np.inf, -np.inf], np.nan)
    for pid, group in data[data["player_id"].ne("")].groupby("player_id"):
        group = group.sort_values("date", na_position="first", kind="stable")
        teams = group["team_id"].dropna()
        team = ident(teams.iloc[-1]) if len(teams) else ""
        games = group[group["md"].isin(all_dates)].drop_duplicates("md", keep="last").sort_values("md")
        appearances = games[games["mp"].gt(0)].tail(last_games)
        app_count = len(appearances)
        app_avg = float(appearances["p"].mean()) if app_count and appearances["p"].notna().all() else np.nan
        dates = sorted(finished.get(team, set()))[-last_games:]
        known = games.set_index("md")
        points = []
        for date in dates:
            if date not in known.index:
                continue
            row = known.loc[date]
            if pd.notna(row["p"]):
                points.append(float(row["p"]))
            elif pd.notna(row["mp"]) and row["mp"] == 0:
                points.append(0.0)
        match_avg = float(np.mean(points)) if dates and len(points) == len(dates) else np.nan
        weighted = .4 * app_avg + .6 * match_avg
        result.append(dict(player_id=pid, last5_appearances_avg=app_avg,
            last5_matchdays_avg=match_avg, last5_weighted_avg=weighted,
            last5_appearances_recorded=app_count, last5_matchdays_known=len(points),
            last5_matchdays_target=len(dates)))
    out = pd.DataFrame(result, columns=["player_id"] + RECENT_COLUMNS)
    for name in RECENT_AVERAGES:
        out[name] = pd.to_numeric(out[name], errors="coerce").round(2)
    return out
