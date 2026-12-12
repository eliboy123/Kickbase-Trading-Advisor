from features.predictions.predictions import live_data_predictions, join_current_market, join_current_squad, estimate_start_11_from_minutes, calculate_kickbase_points, full_market_inventory, personal_transfer_inventory
from features.predictions.preprocessing import preprocess_player_data, split_data
from features.predictions.modeling import train_model_cached, evaluate_model
from kickbase_api.league import get_league_id
from kickbase_api.user import login
from features.notifier import send_mail
from features.predictions.data_handler import (
    create_player_data_table,
    save_player_data_to_db,
    load_player_data_from_db,
)
from features.budgets import calc_manager_budgets
from IPython.display import display as _display
from features.predictions.recent_points import RECENT_AVERAGES, RECENT_COLUMNS
from dotenv import load_dotenv
import os, pandas as pd

def display(frame):
    # Keep exact decimals visible while leaving numeric model data untouched.
    if isinstance(frame, pd.DataFrame):
        frame = frame.copy()
        for col in RECENT_AVERAGES:
            if col in frame:
                frame[col] = frame[col].map(lambda v: f'{v:.2f}' if pd.notna(v) else 'NaN')
    _display(frame)

# Load environment variables from .env file
load_dotenv()
from kickbase_api.config import enable_analysis_cache
from features.predictions.opponents import opponent_inventory, opponent_summary, trade_matches, compare_and_store_snapshot, fetch_opponent_rosters
from features.predictions.targeted import relevant_ids, training_snapshot, refresh_relevant, market_date
from kickbase_api.user import get_players_in_squad
from kickbase_api.config import BASE_URL, get_json_with_token
enable_analysis_cache()
import argparse
parser = argparse.ArgumentParser()
parser.add_argument('--mode', choices=['auto', 'quick', 'full', 'opponents', 'maintenance', 'roster-check'], default=os.getenv('KICK_ANALYSIS_MODE', 'auto'))
mode = parser.parse_args().mode
if mode == 'maintenance':
    os.environ['KICK_FORCE_RELOAD'] = '1'
print(f'Analysis mode: {mode}') 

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

# Discover actual current membership before any historical requests.
opponent_snapshot = fetch_opponent_rosters(token, league_id)
print("\n=== LIVE OPPONENT ROSTER CHECK ===")
display(opponent_snapshot[1])
if mode == "roster-check":
    if opponent_snapshot[1].empty or not opponent_snapshot[1]["status"].eq("OK").all():
        raise SystemExit("Opponent roster check incomplete")
    raise SystemExit(0)
own_records = get_players_in_squad(token, league_id)["it"]
market_records = get_json_with_token(f"{BASE_URL}/leagues/{league_id}/market", token)["it"]
ids = relevant_ids(own_records, market_records, opponent_snapshot[0])


# Calculate (estimated) budgets of all managers in the league
manager_budgets_df = calc_manager_budgets(token, league_id, league_start_date, start_budget)
print("\n=== Manager Budgets ===")
display(manager_budgets_df)

# Historical training data is frozen independently from daily league refreshes.
create_player_data_table()
if mode == "maintenance":
    save_player_data_to_db(token, competition_ids, last_mv_values, last_pfm_values, True)
training_df = training_snapshot(reset=(mode == "maintenance"))
if training_df.empty:
    raise SystemExit("Training database missing. Run explicit maintenance once.")
player_df, valid_ids, live_values = refresh_relevant(
    token, ids, load_player_data_from_db(), force=(mode == "full"))
print("Data loaded from database.")

# Use a fixed training cutoff so the unchanged snapshot reuses its model.
training_date = pd.to_datetime(training_df.loc[training_df["mv"].notna(), "date"]).max().date()
proc_player_df, _ = preprocess_player_data(training_df, as_of=training_date)
X_train, X_test, y_train, y_test = split_data(proc_player_df, features, target)
print("Data preprocessed.")
model = train_model_cached(X_train, y_train)
signs_percent, rmse, mae, r2 = evaluate_model(model, X_test, y_test)
print(f"Model evaluation: Signs correct={signs_percent:.2f}%, RMSE={rmse:.2f}, MAE={mae:.2f}, R2={r2:.2f}")

# Preserve the original feature context, but predict only current relevant players
# with verified, dated market history; never label a stale estimate as new.
_, today_df = preprocess_player_data(player_df, as_of=market_date())
today_df = today_df[today_df["player_id"].astype(str).isin(valid_ids) & today_df["mv"].notna()].copy()
today_df = today_df.sort_values("date").drop_duplicates("player_id", keep="last")
if today_df.empty:
    live_predictions_df = pd.DataFrame(columns=["player_id","first_name","last_name","position","team_name","date","mv_change_1d","mv_trend_1d","mv","predicted_mv_target"])
else:
    live_predictions_df = live_data_predictions(today_df, model, features)
live_predictions_df["player_id"] = live_predictions_df["player_id"].astype(str)
print(f"Current league forecasts: {len(live_predictions_df)}/{len(ids)}")
if len(live_predictions_df) < len(ids):
    print("Forecasts missing for players without verified current market history; never substitute stale forecasts.")

# Recent playing-time heuristic, not the official starting-XI probability.
start_estimates = estimate_start_11_from_minutes(player_df)
try:
    point_schedule = get_json_with_token(f"{BASE_URL}/competitions/{competition_ids[0]}/matchdays", token)
except Exception as exc:
    point_schedule = None
    print(f"Recent points: verified fixture schedule unavailable ({type(exc).__name__})")
point_stats = calculate_kickbase_points(player_df, schedule=point_schedule)
print("Recent points: 40% last five appearances + 60% last five completed team fixtures; unknown data remains NaN.")
print("last5_avg_points is the legacy recorded-points average, retained for archive compatibility.")

print("\nStart XI estimate: share of last completed matches with 60+ minutes (proxy only).")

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
market_recommendations_df = join_current_market(token, league_id, live_predictions_df, start_estimates, point_stats)
print("\n=== Market Recommendations ===")
display(market_recommendations_df)

# Join with current players on the team
squad_recommendations_df = join_current_squad(token, league_id, live_predictions_df, start_estimates, point_stats)
print("\n=== FULL SQUAD (UNFILTERED) ===")
print(f"Total Kickbase squad players: {len(squad_recommendations_df)}")
display(squad_recommendations_df)
print("Missing model forecasts are shown as NaN, not silently removed.")

# Read-only acquisition costs and trading ledger. Never infer a cost from market value.
print("\n=== MY ACQUISITION COSTS AND TRADING P&L ===")
try:
    from kickbase_api.config import BASE_URL, get_json_with_token
    from kickbase_api.user import get_username
    import math

    owner = get_username(token)
    feed = get_json_with_token(f"{BASE_URL}/leagues/{league_id}/activitiesFeed?max=5000", token)
    events = feed.get("af")
    if not isinstance(events, list) or not owner:
        raise ValueError("Activity feed or own username unavailable")
    if len(events) >= 5000:
        print("Warning: activity feed may be truncated; ledger is partial.")
    trades = []
    for entry in events:
        if entry.get("t") != 15:
            continue
        d = entry.get("data") or {}
        if owner not in (d.get("byr"), d.get("slr")):
            continue
        dt = entry.get("dt")
        if not isinstance(dt, str) or not dt:
            print("Warning: own transfer without timestamp; ledger may be incomplete.")
            continue
        if dt < league_start_date:
            continue
        pid = str(d.get("pi") or "")
        price = pd.to_numeric(d.get("trp"), errors="coerce")
        if not pid:
            print("Warning: own transfer without player ID; ledger may be incomplete.")
            continue
        if pd.isna(price) or not math.isfinite(float(price)) or price < 0:
            price = None
        else:
            price = int(price)
        trades.append((dt, pid, d.get("pn"), d.get("byr") == owner, price))

    # Process chronological events; same-player timestamp ties are ambiguous.
    trades.sort(key=lambda t: t[0])
    from collections import Counter
    ties = Counter((t[0], t[1]) for t in trades)
    holdings = {}
    realized = []
    for dt, pid, name, bought, price in trades:
        if ties[(dt, pid)] > 1:
            holdings.pop(pid, None)
            print(f"Warning: ambiguous transfer timestamp for player {pid}; skipped.")
            continue
        if bought:
            holdings[pid] = (dt, price)
        else:
            purchase = holdings.pop(pid, None)
            cost = purchase[1] if purchase else None
            realized.append({
                "player_id": pid, "player": name,
                "purchase_date": purchase[0] if purchase else None,
                "sale_date": dt, "purchase_price": cost, "sale_price": price,
                "realized_profit": price - cost if price is not None and cost is not None else None,
            })
    rows = []
    for p in squad_recommendations_df.to_dict("records"):
        pid = str(p["player_id"])
        purchase = holdings.get(pid)
        cost = purchase[1] if purchase else None
        mv = pd.to_numeric(p.get("mv"), errors="coerce")
        growth = pd.to_numeric(p.get("predicted_mv_target"), errors="coerce")
        profit = mv - cost if cost is not None and pd.notna(mv) else None
        row = {
            "player_id": pid, "player": p["last_name"],
            "purchase_date": purchase[0] if purchase else None,
            "purchase_price": cost, "market_value": mv,
            "unrealized_profit": profit,
            "return_pct": round(100 * profit / cost, 2) if profit is not None and cost else None,
            "forecast_daily_change": growth,
        }
        for days in (1, 3, 7):
            row[f"scenario_profit_{days}d"] = (
                mv + days * growth - cost
                if cost is not None and pd.notna(mv) and pd.notna(growth) else None
            )
        rows.append(row)
    cost_df = pd.DataFrame(rows)
    print("Current holdings: acquisition prices matched by player ID and latest unsold purchase.")
    display(cost_df)
    print("Projection scenarios assume constant daily forecast; not guaranteed.")
    realized_df = pd.DataFrame(realized, columns=["player_id", "player", "purchase_date",
        "sale_date", "purchase_price", "sale_price", "realized_profit"])
    print("\n=== MY COMPLETED SALES ===")
    display(realized_df)
    known_realized = pd.to_numeric(realized_df["realized_profit"], errors="coerce")
    known_unrealized = pd.to_numeric(cost_df["unrealized_profit"], errors="coerce") if not cost_df.empty else pd.Series(dtype=float)
    print(f"Verified cost basis: {known_unrealized.notna().sum()}/{len(cost_df)} current players")
    print(f"Matched realized sales: {known_realized.notna().sum()}/{len(realized_df)}")
    print(f"Known realized P&L: {known_realized.sum(min_count=1):,.0f} EUR")
    print(f"Known unrealized P&L: {known_unrealized.sum(min_count=1):,.0f} EUR")
    print(f"Combined known trading P&L: {pd.concat([known_realized, known_unrealized]).sum(min_count=1):,.0f} EUR")
    print("Unknown acquisition costs (including initial allocations) are excluded; totals may be partial.")
except Exception as exc:
    print(f"Trading ledger unavailable ({type(exc).__name__}); existing report continues.")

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
            **{col: owned.get(col) for col in RECENT_COLUMNS},
            "start_11_est_pct": owned["start_11_est_pct"],
            "predicted_mv_target": owned["predicted_mv_target"],
            "availability_status": owned["availability_status"],
        })
    if len(selected) > 11 or len({p["slot"] for p in selected}) != len(selected) or len({p["player_id"] for p in selected}) != len(selected):
        raise ValueError("Invalid or ambiguous lineup slots; not inferring starters.")
    selected_ids = {p["player_id"] for p in selected}
    columns = ["slot", "player_id", "last_name", "team_name", "position", "mv",
               "last5_avg_points", *RECENT_COLUMNS, "start_11_est_pct", "predicted_mv_target", "availability_status"]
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
    known_weighted = actual_df["last5_weighted_avg"].notna().sum()
    print(f"Weighted historical lineup sum ({known_weighted}/{len(actual_df)} known): " + str(actual_df["last5_weighted_avg"].sum(min_count=1)))
    print("\n=== MY BENCH / NOT SELECTED ===")
    display(squad_recommendations_df.loc[
        ~squad_recommendations_df["player_id"].astype(str).isin(selected_ids),
        ["player_id", "last_name", "team_name", "position", "mv", "last5_avg_points", *RECENT_COLUMNS,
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
print("\\n=== Squad: Lowest Kickbase Points (Weighted Recent Average) ===")
low_points_df = squad_recommendations_df.sort_values(
    ["last5_weighted_avg", "season_avg_points"], ascending=[True, True],
    na_position="last"
)
display(low_points_df[[
    "last_name", "team_name", *RECENT_COLUMNS, "last5_avg_points", "last5_points",
    "last5_games_recorded", "season_avg_points", "season_points_cached",
    "season_games_recorded", "start_11_est_pct"
]])
print("Points are based on completed matchdays in the cached performance data, not live official totals.")

opponent_df = pd.DataFrame()
# Enrich the already fetched roster snapshot after the own-player report.
opponent_analysis_ok = False
try:
    opponent_df, opponent_coverage = opponent_inventory(
        token, league_id, live_predictions_df, start_estimates, point_stats,
        detailed_status=True, snapshot=opponent_snapshot)
    opponent_analysis_ok = not opponent_coverage.empty and opponent_coverage["status"].eq("OK").all()
    print("\n=== OPPONENT ROSTER COVERAGE ===")
    display(opponent_coverage)
    print("\n=== OPPONENT SQUADS ===")
    display(opponent_df)
    if not opponent_df.empty:
        print("\n=== OPPONENT POSITION COUNTS ===")
        display(opponent_df.groupby(["manager", "position"], dropna=False).size().unstack(fill_value=0))
        summary = opponent_summary(opponent_df, manager_budgets_df)
        print("\n=== OPPONENT SUMMARY ===")
        display(summary)
        print("Strength proxy and depth targets are heuristics, not confirmed lineups. Unknown status is not fitness.")
        print("\n=== POSSIBLE P2P PARTNERS ===")
        display(trade_matches(squad_recommendations_df, summary, opponent_df))
        print("\n=== OPPONENT CHANGES SINCE LAST COMPLETE SNAPSHOT ===")
        display(compare_and_store_snapshot(league_id, opponent_df, opponent_coverage))
except Exception as exc:
    opponent_analysis_ok = False
    print(f"Opponent analysis unavailable: {type(exc).__name__}")

if not opponent_analysis_ok or len(live_values) != len(ids):
    print("REPORT INCOMPLETE: opponent roster or live player coverage failed. Do not treat this as a successful run.")
    raise SystemExit(2)

# Three upcoming real Bundesliga opponents per relevant player.
# Separate output per fixture lets ChatGPT choose any horizon later.
try:
    from features.predictions.fixture_scores import (
        report as fixture_report, player_scores, VARIANTS, CRITERIA,
        STANDARD, RANGES, FIXTURE_WEIGHTS, PLAYER_WEIGHTS)
    print("\n=== NEXT THREE FIXTURES: METHOD ===")
    print("Higher = more favourable; heuristic scores, not win or lineup probabilities.")
    print("Criteria:", dict(zip(CRITERIA, STANDARD)), "ranges:", dict(zip(CRITERIA,RANGES)))
    print("Fixture weights:", FIXTURE_WEIGHTS, "weight scenarios:",len(VARIANTS))
    print("Table: reverse rank percentile; form: reverse last-five points rate.")
    print("Injuries: AP-weighted absence share x400, capped at 100; doubts half; current snapshot, not future prognosis.")
    print("Workload: matches in prior 7 days, incl. DFB Cup and UEFA competitions; 3 matches =100. Public ESPN schedule, no account data sent.")
    print("Position proxy: GK/DEF weaker opposing attack; MF attack/defence blend; FWD goals conceded. Goals per match, not actual positional Kickbase points conceded.")
    print("Missing criteria: renormalized partial scores, coverage explicitly printed. Rank ranges only among complete players.")
    fixture_rows, fixture_summary = fixture_report(token, ids)
    print("\n=== NEXT THREE FIXTURES: PER PLAYER AND MATCH ===")
    print(fixture_rows.to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    print("\n=== FIXTURE SCORE SENSITIVITY ===")
    print(fixture_summary.to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    print("Complete fixture coverage:",int(fixture_summary["full_criteria"].sum()),"/",len(ids))
    print("\n=== GENERAL PLAYER SCORE ===")
    print("Weights: weighted recent points, 60min appearance proxy, fixture score, relative daily MV trend, weighted recent points per million, season average:",PLAYER_WEIGHTS)
    print("Scales: 150 points/game=100; 10 points/game per million EUR=100; daily MV change -3% to +3% maps 0 to 100. Own availability listed separately.")
    combined_scores = player_scores(fixture_summary, squad_recommendations_df, full_market_df,
        opponent_df, point_stats, start_estimates, live_predictions_df, live_values)
    print(combined_scores.sort_values("player_standard",ascending=False,na_position="last").to_string(index=False,float_format=lambda x:f"{x:.2f}"))
except Exception as exc:
    print(f"FIXTURE SCORE WARNING: {type(exc).__name__}: {exc}")
    print("Fixture analysis unavailable; no fixture values invented.")

# Send email with recommendations
send_mail(manager_budgets_df, market_recommendations_df, squad_recommendations_df, email)
