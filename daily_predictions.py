from features.predictions.predictions import live_data_predictions, join_current_market, join_current_squad, estimate_start_11_from_minutes, calculate_kickbase_points, full_market_inventory, personal_transfer_inventory
from features.predictions.preprocessing import preprocess_player_data, split_data
from features.predictions.modeling import train_model, evaluate_model
from kickbase_api.league import get_league_id
from kickbase_api.user import login
from features.notifier import send_mail
from features.predictions.data_handler import (
    create_player_data_table,
    check_if_data_reload_needed,
    save_player_data_to_db,
    load_player_data_from_db,
)
from features.budgets import calc_manager_budgets
from IPython.display import display
from dotenv import load_dotenv
import os, pandas as pd

# Load environment variables from .env file
load_dotenv() 

# ----------------- Notes & TODOs -----------------

# TODO Fix the UTC timezone problems in the github actions scheduling
# TODO Add prediction of 3, 7 days, to give more context
# TODO Based upon the overpay of the other users, calculate a max price to pay for a player
# TODO Add features like starting 11 probability, injuries, ...
# TODO Improve budget calculation, weird bug that for me the budgets is 513929 off, idk why, checked everything

# ----------------- SYSTEM PARAMETERS -----------------
# Should be left unchanged unless you know what you're doing

last_mv_values = 365    # in days, max 365
last_pfm_values = 50    # in matchdays, max idk

# which features to use for training and prediction
features = [
    "p", "mv", "days_to_next", 
    "mv_change_1d", "mv_trend_1d", 
    "mv_change_3d", "mv_vol_3d",
    "mv_trend_7d", "market_divergence"
]

# what column to learn and predict on
target = "mv_target_clipped"

# Set dot as thousands separator for better readability
pd.options.display.float_format = lambda x: '{:,.0f}'.format(x).replace(',', '.')

# Show all columns when displaying dataframes
pd.set_option("display.max_columns", None)
pd.set_option("display.max_rows", None)
pd.set_option("display.width", 1000)

# ----------------- USER SETTINGS -----------------
# Adjust these settings to your preferences

competition_ids = [1]                   # 1 = Bundesliga, 2 = 2. Bundesliga, 3 = La Liga
league_name = "kickbase 1"  # Name of your league, must be exact match, can be done via env or hardcoded
start_budget = 50_000_000               # Starting budget of your league, used to calculate current budgets of other managers
league_start_date = "2026-08-28"        # Start date of your league, used to filter activities, format: YYYY-MM-DD
email = os.getenv("EMAIL_USER")         # Email to send recommendations to, can be the same as EMAIL_USER or different

# ---------------------------------------------------

# Load environment variables and login to kickbase
USERNAME = os.getenv("KICK_USER") # DO NOT CHANGE THIS, YOU MUST SET THOSE IN GITHUB SECRETS OR A .env FILE
PASSWORD = os.getenv("KICK_PASS") # DO NOT CHANGE THIS, YOU MUST SET THOSE IN GITHUB SECRETS OR A .env FILE
token = login(USERNAME, PASSWORD)
print("\nLogged in to Kickbase.")

# Get league ID
league_id = get_league_id(token, league_name)

# Calculate (estimated) budgets of all managers in the league
manager_budgets_df = calc_manager_budgets(token, league_id, league_start_date, start_budget)
print("\n=== Manager Budgets ===")
display(manager_budgets_df)

# Data handling
create_player_data_table()
reload_data = check_if_data_reload_needed()
save_player_data_to_db(token, competition_ids, last_mv_values, last_pfm_values, reload_data)
player_df = load_player_data_from_db()
print("\nData loaded from database.")

# Preprocess the data and spit the data
proc_player_df, today_df = preprocess_player_data(player_df)
X_train, X_test, y_train, y_test = split_data(proc_player_df, features, target)
print("\nData preprocessed.")

# Train and evaluate the model
model = train_model(X_train, y_train)
signs_percent, rmse, mae, r2 = evaluate_model(model, X_test, y_test)
print(f"\nModel evaluation:\nSigns correct: {signs_percent:.2f}%\nRMSE: {rmse:.2f}\nMAE: {mae:.2f}\nR2: {r2:.2f}")

# Make live data predictions
live_predictions_df = live_data_predictions(today_df, model, features)

# Recent playing-time heuristic, not the official starting-XI probability.
start_estimates = estimate_start_11_from_minutes(player_df)
point_stats = calculate_kickbase_points(player_df)
print("\\nStart XI estimate: share of last completed matches with 60+ minutes (proxy only).")

# Unfiltered live market inventory: shows ALL Kickbase offers, even if
# their model forecast is negative or unavailable.
full_market_df = full_market_inventory(
    token, league_id, live_predictions_df, start_estimates, point_stats
)
print("\\n=== FULL MARKET (UNFILTERED) ===")
print(f"Total Kickbase market listings: {len(full_market_df)}")
display(full_market_df)
print("Missing model forecasts are shown as NaN, not silently removed.")

# Join with current available players on the market
market_recommendations_df = join_current_market(token, league_id, live_predictions_df, start_estimates)
print("\n=== Market Recommendations ===")
display(market_recommendations_df)

# Join with current players on the team
squad_recommendations_df = join_current_squad(token, league_id, live_predictions_df, start_estimates, point_stats)
print("\n=== FULL SQUAD (UNFILTERED) ===")
print(f"Total Kickbase squad players: {len(squad_recommendations_df)}")
display(squad_recommendations_df)
print("Missing model forecasts are shown as NaN, not silently removed.")

# Read-only actual fantasy lineup, separate from the historical 60-minute proxy.
# /lineup returns player records in 'it'; 'lo' is the assigned lineup slot.
print("\n=== MY ACTUAL KICKBASE LINEUP ===")
try:
    from kickbase_api.config import BASE_URL, get_json_with_token
    lineup_data = get_json_with_token(f"{BASE_URL}/leagues/{league_id}/lineup", token)
    records = lineup_data.get("it") if isinstance(lineup_data, dict) else None
    if not isinstance(records, list) or not all(isinstance(p, dict) for p in records):
        raise ValueError("Unexpected lineup response structure.")
    if not records or not any("lo" in p for p in records):
        raise ValueError("No verifiable lineup slot information in API response.")

    squad_by_id = {
        str(row["player_id"]): row
        for row in squad_recommendations_df.to_dict("records")
    }
    selected = []
    for p in records:
        slot = p.get("lo")
        if slot is None:
            continue
        if isinstance(slot, bool) or not str(slot).isdigit():
            raise ValueError("Unrecognized lineup slot format.")
        pid = str(p.get("i", "") or "")
        if pid in ("", "0"):
            continue  # Empty position; not an actual player.
        owned = squad_by_id.get(pid)
        if owned is None:
            raise ValueError("Lineup contains a player not found in current squad; refresh needed.")
        selected.append({
            "slot": int(slot),
            "player_id": pid,
            "last_name": owned["last_name"],
            "team_name": owned["team_name"],
            "position": owned["position"],
            "mv": owned["mv"],
            "last5_avg_points": owned["last5_avg_points"],
            "start_11_est_pct": owned["start_11_est_pct"],
            "predicted_mv_target": owned["predicted_mv_target"],
            "availability_status": owned["availability_status"],
        })
    if len(selected) > 11 or len({p["slot"] for p in selected}) != len(selected) or len({p["player_id"] for p in selected}) != len(selected):
        raise ValueError("Invalid or ambiguous lineup slots; not inferring starters.")
    selected_ids = {p["player_id"] for p in selected}
    columns = ["slot", "player_id", "last_name", "team_name", "position", "mv",
               "last5_avg_points", "start_11_est_pct", "predicted_mv_target", "availability_status"]
    actual_df = pd.DataFrame(selected, columns=columns).sort_values("slot")
    print(f"Confirmed selected players: {len(actual_df)}/11")
    print(f"Unfilled slots: {11 - len(actual_df)}")
    counts = pd.to_numeric(actual_df["position"], errors="coerce").value_counts()
    if len(actual_df) == 11 and counts.get(1, 0) == 1 and sum(counts.get(k, 0) for k in (2, 3, 4)) == 10:
        print("Formation (derived from selected Kickbase positions): " + "-".join(str(int(counts.get(k, 0))) for k in (2, 3, 4)))
    else:
        print("Formation: not confirmed from complete lineup.")
    display(actual_df)
    print("Sum of available last-5 averages (historical comparison only): " +
          str(actual_df["last5_avg_points"].sum(min_count=1)))
    print("\n=== MY BENCH / NOT SELECTED ===")
    display(squad_recommendations_df.loc[
        ~squad_recommendations_df["player_id"].astype(str).isin(selected_ids),
        ["player_id", "last_name", "team_name", "position", "mv", "last5_avg_points",
         "start_11_est_pct", "predicted_mv_target", "availability_status"]
    ])
    print("Actual fantasy selection from /lineup; not a prediction of real-life starting XIs.")
except Exception as exc:
    print(f"Actual lineup unavailable ({type(exc).__name__}): no starters or bench inferred.")
    if isinstance(exc, ValueError):
        print(str(exc))
    # Keep the existing market and squad report running.

# Read-only inventory of my open bids and own active market listings.
own_bids_df, own_listings_df, transfer_unknown_df = personal_transfer_inventory(
    token, league_id, full_market_df, squad_recommendations_df
)
print("\n=== MY OPEN BIDS ===")
print(f"Identified open bids: {len(own_bids_df)}")
display(own_bids_df)
print(f"Total known bid amount: {own_bids_df['own_bid'].sum():,.0f} EUR")
if own_bids_df["own_bid"].isna().any():
    print("Warning: some bid amounts are unavailable; total is partial.")
print("\n=== MY PLAYERS ON TRANSFER MARKET ===")
print(f"Identified own listings: {len(own_listings_df)}")
display(own_listings_df)
print(f"Total known asking prices (not guaranteed proceeds): {own_listings_df['listing_price'].sum():,.0f} EUR")
if own_listings_df["listing_price"].isna().any():
    print("Warning: some listing prices are unavailable; total is partial.")
if not transfer_unknown_df.empty:
    print("\n=== PERSONAL TRANSFER DATA WARNINGS ===")
    display(transfer_unknown_df)
    print("Personal transfer data may be incomplete; do not treat empty results as no bids or listings.")

# Fitness codes are fetched live on each run, independent of historic minutes.
# A missing/unknown code must never be interpreted as a healthy player.
print("\\n=== Current Injury / Suspension Status (Squad) ===")
display(squad_recommendations_df[[
    "last_name", "team_name", "availability_status", "availability_note",
    "start_11_est_pct"
]])
print("\\n=== Current Injury / Suspension Status (Market) ===")
display(market_recommendations_df[[
    "last_name", "team_name", "availability_status", "availability_note",
    "hours_to_exp"
]])
print("Kickbase st/stxt status only; 'Kein Ausfall gemeldet' does NOT guarantee a start.")
print("Unknown means unavailable or unrecognized status. Always verify near kickoff.")

# Ranking of weakest recent point scorers in the current squad.
# No transfers are triggered by this report.
print("\\n=== Squad: Lowest Kickbase Points (Last 5 Recorded Matches) ===")
low_points_df = squad_recommendations_df.sort_values(
    ["last5_avg_points", "season_avg_points"], ascending=[True, True],
    na_position="last"
)
display(low_points_df[[
    "last_name", "team_name", "last5_avg_points", "last5_points",
    "last5_games_recorded", "season_avg_points", "season_points_cached",
    "season_games_recorded", "start_11_est_pct"
]])
print("Points are based on completed matchdays in the cached performance data, not live official totals.")

# Send email with recommendations
send_mail(manager_budgets_df, market_recommendations_df, squad_recommendations_df, email)
