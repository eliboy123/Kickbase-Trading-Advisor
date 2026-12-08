"""Read-only league roster report, enriched from existing analysis data."""
import pandas as pd
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.manager import get_managers
from kickbase_api.user import get_username

def opponent_inventory(token, league_id, predictions, start_estimates, point_stats):
    own = get_username(token)
    rows, coverage = [], []
    for name, mid in get_managers(token, league_id):
        if name == own:
            continue
        try:
            payload = get_json_with_token(
                f"{BASE_URL}/leagues/{league_id}/managers/{mid}/squad", token)
            items = payload.get("it") if isinstance(payload, dict) else None
            if not isinstance(items, list) or any(
                not isinstance(p, dict) or p.get("i") is None for p in items
            ):
                raise ValueError("Unverified squad response schema")
            if len({str(p["i"]) for p in items}) != len(items):
                raise ValueError("Duplicate roster IDs")
            for p in items:
                rows.append(dict(manager=name, player_id=str(p["i"]),
                                 live_name=p.get("ln"), live_team=p.get("tn"),
                                 live_position=p.get("pos"), live_mv=p.get("mv"),
                                 live_start_probability=p.get("prob")))
            coverage.append(dict(manager=name, roster_count=len(items), status="OK"))
        except Exception as exc:
            coverage.append(dict(manager=name, roster_count=None,
                                 status=f"Unavailable: {type(exc).__name__}"))
            if "rate limit" in str(exc).lower() or "cooldown" in str(exc).lower():
                break
    coverage = pd.DataFrame(coverage)
    if not rows:
        return pd.DataFrame(), coverage
    roster = pd.DataFrame(rows)
    for frame, cols in (
        (predictions, ["last_name", "team_name", "position", "mv", "date",
                       "mv_change_1d", "predicted_mv_target"]),
        (start_estimates, ["start_11_est_pct", "observed_games"]),
        (point_stats, ["season_avg_points", "last5_avg_points", "last5_games_recorded"]),
    ):
        f = frame[["player_id"] + cols].copy()
        f["player_id"] = f["player_id"].astype(str)
        if "date" in f:
            f = f.sort_values("date")
        roster = roster.merge(f.drop_duplicates("player_id", keep="last"),
                              on="player_id", how="left", validate="many_to_one")
    for field, live in (("last_name", "live_name"), ("team_name", "live_team"),
                        ("position", "live_position"), ("mv", "live_mv")):
        roster[field] = roster[live].combine_first(roster[field])
    roster["mv_source"] = roster["live_mv"].notna().map({True:"live", False:"historical"})
    roster["mv"] = pd.to_numeric(roster["mv"], errors="coerce")
    return roster.drop(columns=["live_name","live_team","live_position","live_mv"]), coverage
