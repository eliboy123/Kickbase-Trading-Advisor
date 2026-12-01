from kickbase_api.league import get_league_players_on_market
from kickbase_api.user import get_players_in_squad
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import numpy as np
from features.predictions.availability import get_current_availability

def live_data_predictions(today_df, model, features):
    """Make live data predictions for today_df using the trained model"""

    # Set features and copy df
    today_df_features = today_df[features]
    today_df_results = today_df.copy()

    # Predict mv_target
    today_df_results["predicted_mv_target"] = np.round(model.predict(today_df_features), 2)

    # Sort by predicted_mv_target descending
    today_df_results = today_df_results.sort_values("predicted_mv_target", ascending=False)

    # Filter date to today or yesterday if before 22:15, because mv is updated around 22:15
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    cutoff_time = now.replace(hour=22, minute=15, second=0, microsecond=0)
    date = (now - timedelta(days=1)) if now <= cutoff_time else now
    date = date.date()

    # Drop rows where NaN mv
    today_df_results = today_df_results.dropna(subset=["mv"])

    # Keep only relevant columns
    today_df_results = today_df_results[["player_id", "first_name", "last_name", "position", "team_name", "date", "mv_change_1d", "mv_trend_1d", "mv", "predicted_mv_target"]]

    return today_df_results


def estimate_start_11_from_minutes(player_df, last_games=5):
    """Heuristic only: share of the last completed matchdays with >=60 minutes.

    This is not the official Kickbase starting-XI probability and cannot
    reliably distinguish starters from substitute appearances.
    """
    games = player_df[["player_id", "md", "mp"]].copy()
    games["md"] = pd.to_datetime(games["md"], errors="coerce")
    games["mp"] = pd.to_numeric(games["mp"], errors="coerce")
    today = pd.Timestamp(datetime.now(ZoneInfo("Europe/Berlin")).date())
    games = games[(games["md"] < today) & games["md"].notna() & games["mp"].notna()]
    games = games.sort_values(["player_id", "md"]).drop_duplicates(
        subset=["player_id", "md"], keep="last"
    )
    games = games.groupby("player_id", group_keys=False).tail(last_games)
    result = games.groupby("player_id")["mp"].agg(
        observed_games="count",
        sixty_min_games=lambda minutes: (minutes >= 60).sum(),
    ).reset_index()
    result["start_11_est_pct"] = (
        100 * result["sixty_min_games"] / result["observed_games"]
    ).round(0)
    return result[["player_id", "start_11_est_pct", "observed_games"]]



def calculate_kickbase_points(player_df, season_start="2026-08-01", last_games=5):
    """Summarize actual completed-match Kickbase points from cached performance data.

    Performance points (p) are merged onto multiple daily market-value rows.
    Deduplicate each player's match date before summing, or scores are inflated.
    The figures cover only matches available in our cached performance history,
    not an independently verified official Kickbase season total.
    """
    games = player_df[["player_id", "md", "p", "mp"]].copy()
    games["md"] = pd.to_datetime(games["md"], errors="coerce")
    games["p"] = pd.to_numeric(games["p"], errors="coerce")
    games["mp"] = pd.to_numeric(games["mp"], errors="coerce")
    today = pd.Timestamp(datetime.now(ZoneInfo("Europe/Berlin")).date())
    start = pd.Timestamp(season_start)
    games = games[
        games["md"].notna()
        & (games["md"] >= start)
        & (games["md"] < today)
        & games["p"].notna()
    ]
    games = (
        games.sort_values(["player_id", "md"])
        .drop_duplicates(subset=["player_id", "md"], keep="last")
    )
    if games.empty:
        return pd.DataFrame(columns=[
            "player_id", "season_points_cached", "season_games_recorded",
            "season_avg_points", "last5_points", "last5_avg_points",
            "last5_games_recorded"
        ])

    seasonal = games.groupby("player_id")["p"].agg(
        season_points_cached="sum",
        season_games_recorded="count",
        season_avg_points="mean"
    ).reset_index()

    recent = (
        games.sort_values(["player_id", "md"])
        .groupby("player_id", group_keys=False)
        .tail(last_games)
        .groupby("player_id")["p"]
        .agg(
            last5_points="sum",
            last5_avg_points="mean",
            last5_games_recorded="count"
        )
        .reset_index()
    )
    result = seasonal.merge(recent, on="player_id", how="left")
    for column in ("season_avg_points", "last5_avg_points"):
        result[column] = result[column].round(1)
    return result


def join_current_squad(token, league_id, today_df_results, start_estimates=None, point_stats=None):
    """Report every live squad member, including players without a model forecast."""
    from kickbase_api.config import BASE_URL, get_json_with_token

    columns = [
        "player_id", "last_name", "team_name", "position", "mv",
        "mv_change_yesterday", "predicted_mv_target", "s_11_prob",
        "start_11_est_pct", "observed_games",
        "season_points_cached", "season_games_recorded", "season_avg_points",
        "last5_points", "last5_avg_points", "last5_games_recorded",
        "availability_status", "availability_note", "availability_code",
    ]
    players = get_players_in_squad(token, league_id)["it"]
    if not players:
        return pd.DataFrame(columns=columns)

    # Live squad membership is authoritative, never the prediction table.
    roster = pd.DataFrame(players)
    squad = pd.DataFrame({"player_id": roster["i"].astype(str)})
    for api_key, column in (("ln", "roster_last_name"), ("tn", "roster_team_name"),
                            ("pos", "roster_position"), ("mv", "roster_mv"),
                            ("prob", "s_11_prob")):
        squad[column] = roster[api_key] if api_key in roster else np.nan

    predictions = today_df_results.copy()
    predictions["player_id"] = predictions["player_id"].astype(str)
    predictions = predictions.sort_values("date").drop_duplicates("player_id", keep="last")
    squad = squad.merge(predictions, on="player_id", how="left", validate="many_to_one")
    squad = squad.rename(columns={"mv_change_1d": "mv_change_yesterday"})

    # Use live roster market values where available; cached model values are fallback.
    for field in ("last_name", "team_name", "position", "mv"):
        live = squad[f"roster_{field}"]
        if field in ("position", "mv"):
            live = pd.to_numeric(live, errors="coerce")
        squad[field] = live.combine_first(squad[field])

    if start_estimates is not None:
        estimates = start_estimates.copy()
        estimates["player_id"] = estimates["player_id"].astype(str)
        squad = squad.merge(estimates.drop_duplicates("player_id"),
                            on="player_id", how="left", validate="many_to_one")
    else:
        squad["start_11_est_pct"] = np.nan
        squad["observed_games"] = np.nan

    point_columns = ["season_points_cached", "season_games_recorded", "season_avg_points",
                     "last5_points", "last5_avg_points", "last5_games_recorded"]
    if point_stats is not None:
        points = point_stats.copy()
        points["player_id"] = points["player_id"].astype(str)
        squad = squad.merge(points[["player_id"] + point_columns].drop_duplicates("player_id"),
                            on="player_id", how="left", validate="many_to_one")
    else:
        for column in point_columns:
            squad[column] = np.nan

    # Fetch missing metadata read-only, especially for 500k players without forecasts.
    fields = {"last_name": "ln", "team_name": "tn", "position": "pos", "mv": "mv"}
    missing = squad[list(fields)].isna().any(axis=1)
    for idx in squad.index[missing]:
        pid = squad.at[idx, "player_id"]
        try:
            detail = get_json_with_token(f"{BASE_URL}/competitions/1/players/{pid}", token)
            for column, api_key in fields.items():
                if pd.isna(squad.at[idx, column]):
                    value = detail.get(api_key)
                    if value is not None:
                        squad.at[idx, column] = value
        except Exception as exc:
            print(f"Cannot retrieve details for squad player {pid}: {type(exc).__name__}")
        if pd.isna(squad.at[idx, "last_name"]):
            squad.at[idx, "last_name"] = f"Unbekannt (ID {pid})"

    squad = squad.merge(get_current_availability(token, squad["player_id"]),
                        on="player_id", how="left", validate="many_to_one")
    squad["availability_status"] = squad["availability_status"].fillna("Unbekannt")
    if len(squad) != len(players):
        raise RuntimeError("Squad inventory count does not match the live API roster")
    return squad[columns].sort_values(
        ["predicted_mv_target", "last_name"], ascending=[False, True], na_position="last"
    ).reset_index(drop=True)


# TODO Add fail-safe check before player expires if the prob (starting 11) is still high, so no injuries or anything. if it dropped. dont bid / reccommend
def join_current_market(token, league_id, today_df_results, start_estimates=None):
    """Join the live predictions with the current market data to get bid recommendations"""

    players_on_market = get_league_players_on_market(token, league_id)

    # players_on_market to DataFrame
    market_df = pd.DataFrame(players_on_market)

    # Join market_df ("id") with today_df ("player_id")
    bid_df = (
        pd.merge(today_df_results, market_df, left_on="player_id", right_on="id")
        .drop(columns=["id"])
    )

    # exp contains seconds until expiration
    bid_df["hours_to_exp"] = np.round((bid_df["exp"] / 3600), 2)

    # check if current sysdate + hours_to_exp is after the next 22:00
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    next_22 = now.replace(hour=22, minute=0, second=0, microsecond=0)
    diff = np.round((next_22 - now).total_seconds() / 3600, 2)

    # If hours_to_exp < diff then it expires today
    bid_df["expiring_today"] = bid_df["hours_to_exp"] < diff

    # Drop rows where predicted_mv_target is less than 5000
    bid_df = bid_df[bid_df["predicted_mv_target"] > 5000]

    # Sort by predicted_mv_target descending
    bid_df = bid_df.sort_values("predicted_mv_target", ascending=False)

    # Rename prob to s_11_prob for better understanding
    if "prob" not in bid_df.columns:
        bid_df["prob"] = np.nan  # Placeholder for non-pro users
    bid_df = bid_df.rename(columns={"prob": "s_11_prob"})

    # Rename mv_change_1d to mv_change_yesterday for better understanding
    bid_df = bid_df.rename(columns={"mv_change_1d": "mv_change_yesterday"})

    if start_estimates is not None:
        bid_df = bid_df.merge(start_estimates, on="player_id", how="left")
    else:
        bid_df["start_11_est_pct"] = np.nan
        bid_df["observed_games"] = np.nan

    # Fetch only current market candidates, not the whole player database.
    bid_df = bid_df.merge(
        get_current_availability(token, bid_df["player_id"]),
        on="player_id", how="left"
    )

    # Keep official and heuristic estimates separate.
    bid_df = bid_df[["last_name", "team_name", "mv", "mv_change_yesterday",
                     "predicted_mv_target", "s_11_prob", "start_11_est_pct",
                     "observed_games", "hours_to_exp", "expiring_today",
                     "availability_status", "availability_note",
                     "availability_code"]]

    return bid_df

def full_market_inventory(token, league_id, predictions_df, start_estimates=None,
                          point_stats=None):
    """List ALL listings from the live Kickbase league market.

    Keep offers without model predictions, including negative forecasts.
    Details for players without cached model data are fetched read-only.
    A missing detail or status remains explicitly unknown.
    """
    from kickbase_api.config import BASE_URL, get_json_with_token

    offers = get_league_players_on_market(token, league_id)
    columns = [
        "player_id", "last_name", "team_name", "position", "mv",
        "listing_price", "predicted_mv_target", "last5_avg_points", "last5_games_recorded",
        "start_11_est_pct", "hours_to_exp", "offer_type",
        "availability_status", "availability_note",
    ]
    if not offers:
        return pd.DataFrame(columns=columns)

    market = pd.DataFrame(offers)
    market["player_id"] = market["id"].astype(str)
    predictions = predictions_df.copy()
    predictions["player_id"] = predictions["player_id"].astype(str)
    predictions = predictions.sort_values("date").drop_duplicates("player_id", keep="last")
    inventory = market.merge(predictions, on="player_id", how="left", suffixes=("_offer", ""))

    if start_estimates is not None:
        estimates = start_estimates.copy()
        estimates["player_id"] = estimates["player_id"].astype(str)
        inventory = inventory.merge(
            estimates.drop_duplicates("player_id"), on="player_id", how="left"
        )
    else:
        inventory["start_11_est_pct"] = np.nan

    if point_stats is not None:
        points = point_stats.copy()
        points["player_id"] = points["player_id"].astype(str)
        inventory = inventory.merge(
            points[["player_id", "last5_avg_points", "last5_games_recorded"]]
            .drop_duplicates("player_id"), on="player_id", how="left"
        )
    else:
        inventory["last5_avg_points"] = np.nan
        inventory["last5_games_recorded"] = np.nan

    # Not every offered player has recent model data. Fetch missing metadata
    # individually, without changing any roster or transfer state.
    for idx in inventory.index[inventory["last_name"].isna()]:
        pid = inventory.at[idx, "player_id"]
        try:
            detail = get_json_with_token(
                f"{BASE_URL}/competitions/1/players/{pid}", token
            )
            inventory.at[idx, "last_name"] = detail.get("ln")
            inventory.at[idx, "team_name"] = detail.get("tn")
            inventory.at[idx, "position"] = detail.get("pos")
            if pd.isna(inventory.at[idx, "mv"]):
                inventory.at[idx, "mv"] = detail.get("mv")
        except Exception as exc:
            print(f"Cannot retrieve details for offered player {pid}: {type(exc).__name__}")
        if pd.isna(inventory.at[idx, "last_name"]):
            inventory.at[idx, "last_name"] = f"Unbekannt (ID {pid})"

    inventory["hours_to_exp"] = pd.to_numeric(inventory["exp"], errors="coerce") / 3600
    inventory["offer_type"] = np.where(
        inventory["hours_to_exp"].notna(), "Kickbase-Auktion", "P2P / kein Ablaufdatum"
    )
    inventory = inventory.merge(
        get_current_availability(token, inventory["player_id"]),
        on="player_id", how="left"
    )
    inventory["availability_status"] = inventory["availability_status"].fillna("Unbekannt")
    inventory = inventory.sort_values(
        ["predicted_mv_target", "last_name"], ascending=[False, True], na_position="last"
    )
    return inventory[columns].reset_index(drop=True)
