"""Read-only league roster report, enriched from existing analysis data."""
import pandas as pd
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.manager import get_managers
from kickbase_api.user import get_username
from features.predictions.availability import get_current_availability

def parse_squad(payload):
    """Recognize player records by ID AND player-specific fields; reject ambiguous lists."""
    def scan(value, depth=0):
        if depth > 3:
            return []
        if isinstance(value, list):
            if value and all(isinstance(p, dict) and
                str(p.get("pi", p.get("i", p.get("id", "")))).isdigit() and
                any(k in p for k in ("pos", "mv", "ln", "pn", "n", "playerName"))
                for p in value):
                return [value]
            return []
        if isinstance(value, dict):
            found = []
            for key, child in value.items():
                if key in ("it", "pl", "players", "squad", "items", "data", "team", "p"):
                    found.extend(scan(child, depth + 1))
            return found
        return []
    if isinstance(payload, dict) and payload.get("nps") == 0 and payload.get("it") == []:
        return []
    found = scan(payload)
    if len(found) != 1:
        keys = sorted(str(k) for k in payload) if isinstance(payload, dict) else []
        shapes = []
        if isinstance(payload, dict):
            for k, v in payload.items():
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    shapes.append(f"{k}:{sorted(v[0].keys())}")
                elif isinstance(v, dict):
                    shapes.append(f"{k}:{sorted(v.keys())}")
        raise ValueError(f"Unknown squad schema; keys={keys}; child keys={shapes}")
    records = []
    for p in found[0]:
        pid = str(p.get("pi", p.get("i", p.get("id"))))
        records.append(dict(player_id=pid, live_name=p.get("pn", p.get("ln", p.get("n", p.get("playerName")))),
                            live_team=p.get("tn"), live_position=p.get("pos"), live_mv=p.get("mv"),
                            live_start_probability=p.get("prob"),
                            lineup_slot=p.get("lo"), api_season_points=p.get("p"),
                            api_avg_points=p.get("ap"), acquisition_price_api=p.get("prc")))
    if len({p["player_id"] for p in records}) != len(records):
        raise ValueError("Duplicate roster IDs")
    if isinstance(payload, dict) and payload.get("nps") is not None:
        if int(payload["nps"]) != len(records):
            raise ValueError(f"Squad count mismatch: {len(records)}/{payload['nps']}")
    return records


def fetch_opponent_rosters(token, league_id):
    from kickbase_api.others import get_all_teams
    from kickbase_api.user import get_players_in_squad
    own = get_username(token)
    managers = [(n, str(i)) for n, i in get_managers(token, league_id)]
    opponents = {n:i for n,i in managers if n != own}
    rosters, errors, unverified = {}, {}, set()
    for name, mid in opponents.items():
        try:
            payload = get_json_with_token(f"{BASE_URL}/leagues/{league_id}/managers/{mid}/squad", token)
            if isinstance(payload, dict) and payload.get("u") is not None and str(payload["u"]) != mid:
                raise ValueError("Manager identity mismatch")
            rosters[name] = parse_squad(payload)
            if not isinstance(payload, dict) or payload.get('nps') is None:
                unverified.add(name)
        except Exception as exc:
            errors[name] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            print(f"Opponent roster {name}: {errors[name]}", flush=True)
    missing = set(opponents) - rosters.keys()
    if missing:
        # League-scoped club profiles may expose owner names/IDs. Validate against
        # our authoritative squad before relying on them; never scan all individual players.
        try:
            teams = get_all_teams(token, 1)
            owner_by_id = {i:n for n,i in managers}
            known = {n for n,_ in managers}
            by_owner = {n:[] for n in known}
            for team in teams:
                tid = team["team_id"]
                payload = get_json_with_token(f"{BASE_URL}/leagues/{league_id}/teams/{tid}/teamprofile", token)
                items = payload.get("it")
                if not isinstance(items, list):
                    raise ValueError("Club profile missing player list")
                for p in items:
                    if not isinstance(p, dict):
                        raise ValueError("Invalid club record")
                    name = p.get("onm")
                    owner_id = p.get("oui")
                    mapped = owner_by_id.get(str(owner_id))
                    if name in known and mapped and name != mapped:
                        raise ValueError("Conflicting ownership fields")
                    owner = mapped or (name if name in known else None)
                    if owner:
                        record = dict(p)
                        record.setdefault("tn", team.get("team_name"))
                        by_owner[owner].extend(parse_squad([record]))
            own_ids = {str(p["i"]) for p in get_players_in_squad(token, league_id)["it"]}
            inferred = {p["player_id"] for p in by_owner.get(own, [])}
            if not own_ids or inferred != own_ids:
                raise ValueError("Club ownership fallback failed own-squad cross-check")
            for name in missing:
                group = by_owner[name]
                if group and len({p["player_id"] for p in group}) == len(group):
                    rosters[name] = group
                    unverified.add(name)
                    errors.pop(name, None)
        except Exception as exc:
            print(f"Club roster fallback unavailable: {type(exc).__name__}: {str(exc) if isinstance(exc, ValueError) else ''}", flush=True)
    rows, coverage = [], []
    own_ids = {str(p["i"]) for p in get_players_in_squad(token, league_id)["it"]}
    seen = set(own_ids)
    for name in opponents:
        group = rosters.get(name)
        ids = {p["player_id"] for p in group} if group else set()
        if group is None or seen.intersection(ids):
            coverage.append(dict(manager=name, roster_count=None, status="Unavailable", detail=errors.get(name,"Missing or conflicting roster")))
            continue
        seen.update(ids)
        rows.extend(dict(manager=name, **p) for p in group)
        coverage.append(dict(manager=name, roster_count=len(group), status="Unverified count" if name in unverified else "OK", detail=None))
    return rows, pd.DataFrame(coverage)


from features.predictions.recent_points import RECENT_COLUMNS

def opponent_inventory(token, league_id, predictions, start_estimates, point_stats, detailed_status=False, snapshot=None):
    rows, coverage = snapshot if snapshot is not None else fetch_opponent_rosters(token, league_id)
    if not rows:
        return pd.DataFrame(), coverage
    roster = pd.DataFrame(rows)
    for frame, cols in (
        (predictions, ["last_name", "team_name", "position", "mv", "date",
                       "mv_change_1d", "predicted_mv_target"]),
        (start_estimates, ["start_11_est_pct", "observed_games"]),
        (point_stats, ["season_avg_points", "last5_avg_points", "last5_games_recorded", *RECENT_COLUMNS]),
    ):
        f = frame.reindex(columns=["player_id"] + cols).copy()
        f["player_id"] = f["player_id"].astype(str)
        if "date" in f:
            f = f.sort_values("date")
        roster = roster.merge(f.drop_duplicates("player_id", keep="last"),
                              on="player_id", how="left", validate="many_to_one")
    for field, live in (("last_name", "live_name"), ("team_name", "live_team"),
                        ("position", "live_position"), ("mv", "live_mv")):
        roster[field] = roster[live].combine_first(roster[field])
    # The model history is checked in targeted.refresh_relevant. Keep the
    # source explicit when opponent records omit the live market value.
    roster["mv_source"] = roster["live_mv"].notna().map({True:"live", False:"historical"})
    roster["mv"] = pd.to_numeric(roster["mv"], errors="coerce")
    # For missing names/teams and current market values, reuse already fetched
    # competition details from the targeted refresh cache.
    if detailed_status:
        for idx in roster.index:
            pid = roster.at[idx, "player_id"]
            try:
                detail = get_json_with_token(f"{BASE_URL}/competitions/1/players/{pid}", token)
                for field, key in (("last_name","ln"),("team_name","tn"),("position","pos"),("mv","mv")):
                    if detail.get(key) is not None and (field == "mv" or pd.isna(roster.at[idx, field])):
                        roster.at[idx, field] = detail[key]
                        if field == "mv":
                            roster.at[idx,"mv_source"] = "live"
            except Exception:
                pass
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
        points = pd.to_numeric(group["last5_weighted_avg"], errors="coerce")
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
                         avg_last5_weighted=points.mean(), strength_proxy_100=score,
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
