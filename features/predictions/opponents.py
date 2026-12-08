"""Read-only league roster report, enriched from existing analysis data."""
import pandas as pd
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.manager import get_managers
from kickbase_api.user import get_username
from features.predictions.availability import get_current_availability

def opponent_inventory(token, league_id, predictions, start_estimates, point_stats, detailed_status=False):
    own = get_username(token)
    rows, coverage = [], []
    blocked = False
    for name, mid in get_managers(token, league_id):
        if name == own:
            continue
        if blocked:
            coverage.append(dict(manager=name, roster_count=None, status="Skipped: rate limit"))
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
                blocked = True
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
    if detailed_status:
        roster = roster.merge(get_current_availability(token, roster["player_id"]), on="player_id", how="left", validate="many_to_one")
    else:
        roster["availability_status"] = "Unbekannt"
        roster["availability_note"] = None
    return roster.drop(columns=["live_name","live_team","live_position","live_mv"]), coverage

def opponent_summary(roster, budgets):
    """Descriptive roster strength proxy (not a calibrated win probability)."""
    rows = []
    for manager, group in roster.groupby("manager"):
        pos = pd.to_numeric(group["position"], errors="coerce")
        points = pd.to_numeric(group["last5_avg_points"], errors="coerce")
        minutes = pd.to_numeric(group["start_11_est_pct"], errors="coerce")
        known = group["availability_status"].ne("Unbekannt") & ~group["availability_status"].str.contains("Unbekannter", na=False)
        unavailable = known & group["availability_status"].ne("Kein Ausfall gemeldet")
        # Score only when the roster has sufficient historical observations.
        # 150 points/game is an explicit heuristic benchmark, not a league maximum.
        playable = points[~unavailable].dropna().nlargest(11)
        score = None
        if len(playable) == 11 and minutes.notna().mean() >= 0.8:
            score = round(100 * (0.65 * min(1, max(0, playable.mean()/150))
                                + 0.35 * min(1, max(0, minutes[~unavailable].nlargest(11).mean()/100))))
        # Depth targets for a 4-4-2 plus one backup per outfield position.
        targets = {1:1, 2:5, 3:5, 4:3}
        counts = {k:int((pos == k).sum()) for k in targets}
        needs = [label for k,label in ((1,"TW"),(2,"ABW"),(3,"MF"),(4,"ST"))
                 if counts[k] < targets[k]]
        budget = budgets.loc[budgets["User"] == manager, "Available Budget"]
        rows.append(dict(manager=manager, squad_size=len(group),
                         roster_mv_sum=group["mv"].sum(min_count=1),
                         mv_coverage=int(group["mv"].notna().sum()),
                         forecast_daily_change_sum=group["predicted_mv_target"].sum(min_count=1),
                         forecast_coverage=int(group["predicted_mv_target"].notna().sum()),
                         status_unknown=int((~known).sum()),
                         status_flagged=int(unavailable.sum()),
                         avg_last5=points.mean(), strength_proxy_100=score,
                         depth_need=" / ".join(needs) if pos.notna().all() else "Unknown: positions missing",
                         available_budget_est=budget.iloc[0] if not budget.empty else None))
    return pd.DataFrame(rows)


def trade_matches(own, summary, roster):
    """Possible partners from positional depth only; not confirmed willingness."""
    result = []
    labels = {1:"TW",2:"ABW",3:"MF",4:"ST"}
    for p in own.to_dict("records"):
        pos = pd.to_numeric(p.get("position"), errors="coerce")
        label = labels.get(pos)
        if not label:
            continue
        for manager in summary.to_dict("records"):
            if label not in manager["depth_need"].split(" / "):
                continue
            budget = manager["available_budget_est"]
            mv = pd.to_numeric(p.get("mv"), errors="coerce")
            if pd.notna(budget) and pd.notna(mv) and budget >= mv:
                result.append(dict(player=p["last_name"], player_id=p["player_id"],
                                   position=label, possible_partner=manager["manager"],
                                   market_value=mv, available_budget_est=budget,
                                   reason="Position depth below heuristic target"))
    return pd.DataFrame(result)

def compare_and_store_snapshot(league_id, roster, coverage):
    """Compare only complete opponent roster snapshots; preserve old on partial data."""
    import json
    import os
    from datetime import datetime, timezone
    from pathlib import Path
    if coverage.empty or not coverage["status"].eq("OK").all():
        print("Opponent snapshot not replaced: incomplete coverage.")
        return pd.DataFrame()
    directory = Path("runs") / ".opponent-snapshots"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # League ID is only used as a local filename, never emitted to the report.
    import hashlib
    key = hashlib.sha256(str(league_id).encode()).hexdigest()[:16]
    path = directory / (key + ".json")
    cols = ["manager","player_id","last_name","mv","mv_source"]
    records = json.loads(roster[cols].to_json(orient="records"))
    changes = []
    try:
        prior = json.loads(path.read_text())
        print("Previous complete opponent snapshot:", prior["timestamp"])
        old = {(p["manager"],p["player_id"]):p for p in prior["players"]}
        new = {(p["manager"],p["player_id"]):p for p in records}
        for k in sorted(old.keys() | new.keys()):
            a,b = old.get(k),new.get(k)
            if a is None:
                changes.append(dict(manager=k[0],player=b["last_name"],change="Added",mv_change=None))
            elif b is None:
                changes.append(dict(manager=k[0],player=a["last_name"],change="Removed",mv_change=None))
            elif a["mv_source"] == b["mv_source"] == "live" and a["mv"] is not None and b["mv"] is not None and a["mv"] != b["mv"]:
                changes.append(dict(manager=k[0],player=b["last_name"],change="Market value",mv_change=b["mv"]-a["mv"]))
    except (OSError, ValueError, KeyError, TypeError):
        print("No readable previous complete opponent snapshot.")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"timestamp":datetime.now(timezone.utc).isoformat(),"players":records},ensure_ascii=False))
    os.replace(tmp,path)
    return pd.DataFrame(changes,columns=["manager","player","change","mv_change"])
