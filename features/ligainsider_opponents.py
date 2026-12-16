"""Join the final advisor's current-run scorer to the existing opponent inventory.

No API calls, no database writes, and no new transfer actions. The context is
one-shot and process-local; never load another run's LigaInsider observations.
"""
import json
from collections import Counter
import math
import pandas as pd

_context=None

def clear_context():
    global _context
    _context=None

def register_context(day, stamp, scorer, *, market_ids, own_ids):
    global _context
    _context=dict(day=day,stamp=stamp,scorer=scorer,
                  market_ids=set(market_ids),own_ids=set(own_ids))

def finite(x):
    try:
        v=float(x)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError):
        return None

def player_id(x):
    v=finite(x)
    return str(int(v)) if v is not None and v>0 and v.is_integer() else None

def text_value(x):
    return str(x) if x is not None and not pd.isna(x) else None

def report_opponents(frame, coverage=None):
    """Emit one comparable forecast for each validated opponent roster row.

    An opponent's current fantasy selection is distinct from real starting XI.
    The same own-model scale is used for comparability, not an independently
    calibrated opponent forecast. Missing model history stays visibly fallback.
    """
    global _context
    ctx=_context
    clear_context()
    print("\n=== LIGAINSIDER OPPONENT CONTEXT ===")
    if ctx is None:
        print("Opponent forecasts unavailable: no current-run final forecast context.")
        return []
    required={"manager","player_id","last_name","team_name","position","mv","lineup_slot","last5_avg_points"}
    if not isinstance(frame,pd.DataFrame) or frame.empty or not required.issubset(frame.columns):
        print("Opponent forecasts unavailable: detailed opponent inventory missing or incomplete schema.")
        return []
    roster=frame.to_dict("records")
    ids=Counter(player_id(p.get("player_id")) for p in roster)
    owners={text_value(p.get("manager")) for p in roster}-{None}
    coverage_ok=isinstance(coverage,pd.DataFrame) and not coverage.empty and {"manager","status","roster_count"}.issubset(coverage.columns)
    verified=set()
    expected_owners=set(owners)
    if coverage_ok:
        expected_owners.update(text_value(n) for n in coverage["manager"] if text_value(n))
        for p in coverage.to_dict("records"):
            name=text_value(p.get("manager"))
            count=finite(p.get("roster_count"))
            if p.get("status")=="OK" and count==sum(text_value(r.get("manager"))==name for r in roster):
                verified.add(name)
    owners_with_slots={text_value(p.get("manager")) for p in roster if finite(p.get("lineup_slot")) is not None and finite(p.get("lineup_slot"))>=0 and finite(p.get("lineup_slot")).is_integer()}
    rows=[]
    rejected=0
    for p in roster:
        pid=player_id(p.get("player_id"))
        manager=text_value(p.get("manager"))
        if not pid or not manager or ids[pid]!=1 or pid in ctx["own_ids"]:
            rejected+=1
            continue
        try:
            q=dict(p,player_id=pid)
            row=ctx["scorer"](q,"opponent")
            obs=row.get("ligainsider") or {}
            slot=finite(p.get("lineup_slot"))
            # Missing slot is not proof of bench if roster count is unverified.
            selection="selected" if slot is not None and slot>=0 and slot.is_integer() else "not_selected" if manager in verified and manager in owners_with_slots else "unknown"
            record=dict(manager=manager,player_id=pid,name=text_value(p.get("last_name")) or pid,
                club=text_value(p.get("team_name")),position=row.get("position"),
                fantasy_selection=selection,lineup_slot=int(slot) if slot is not None and slot>=0 and slot.is_integer() else None,roster_verified=manager in verified,
                on_market=pid in ctx["market_ids"],ligainsider_status=obs.get("status","unknown"),
                competition_count=obs.get("competition_count"),ligainsider=row.get("ligainsider"),
                mv=row.get("mv"),daily_mv_change=row.get("daily_mv_change"),
                last5_weighted=finite(p.get("last5_weighted_avg")),start60_proxy=finite(p.get("start_11_est_pct")),
                availability_status=text_value(p.get("availability_status")),
                expected=row["expected"],baseline_expected=row["baseline_expected"],ligainsider_delta=row["ligainsider_delta"],
                robust_avg=row.get("robust_avg"),robust_expected=row.get("robust_expected"),robust_n=row.get("robust_n"),robust_flags=row.get("robust_flags",[]),
                points_per_million=row["points_per_million"],availability=row["availability"],rotation=row["rotation"],
                risk=row["risk"],source=row["source"],own_model_scale=row["scale"],
                matchday=ctx["day"],captured=ctx["stamp"])
            encoded=json.dumps(record,ensure_ascii=False,allow_nan=False)
            rows.append(record)
            print(encoded)
        except Exception as exc:
            rejected+=1
            print(f"Opponent forecast unavailable for player {pid}: {type(exc).__name__}")
    known=sum(r["ligainsider_status"]!="unknown" for r in rows)
    print(f"LigaInsider opponents: {known}/{len(roster)} linked; {len(rows)}/{len(roster)} scored; {len(verified)}/{len(expected_owners)} rosters verified; rejected={rejected}")
    if not rows:
        return rows
    df=pd.DataFrame(rows)
    print("\n=== FINAL OPPONENT PLAYER POINTS ===")
    cols=["manager","name","club","position","fantasy_selection","ligainsider_status","competition_count","expected","baseline_expected","ligainsider_delta","mv","daily_mv_change","points_per_million","last5_weighted","source","on_market"]
    print(df.sort_values(["manager","expected"],ascending=[True,False])[cols].to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    print("\n=== FINAL OPPONENT MANAGER SUMMARY ===")
    summaries=[]
    for manager,g in df.groupby("manager"):
        selected=g[g.fantasy_selection=="selected"]
        complete=manager in verified and len(selected)==11 and selected.lineup_slot.nunique()==11 and selected.source.ne("fallback").all() and len(g)==sum(text_value(p.get("manager"))==manager for p in roster)
        summaries.append(dict(manager=manager,players=len(g),ligainsider_known=int(g.ligainsider_status.ne("unknown").sum()),
            selected_count=len(selected),selected_forecast=round(selected.expected.sum(),2) if complete else None,
            selected_partial_sum=round(selected.expected.sum(),2) if len(selected) else None,
            selected_fallbacks=int(selected.source.eq("fallback").sum()),
            selection_complete=bool(complete)))
    print(pd.DataFrame(summaries).to_string(index=False))
    print("Selected forecasts use our model scale for comparison, not manager-specific calibration; incomplete selections are not ranked.")
    print("\n=== FINAL P2P OFF-MARKET WATCHLIST ===")
    eligible=df[(~df.on_market)&df.roster_verified&df.ligainsider_status.isin(["starter","alternative"])&df.source.ne("fallback")&(df.availability==1)&df.availability_status.eq("Kein Ausfall gemeldet")&(df.mv>0)&(df.expected>0)]
    print(eligible.sort_values(["expected","points_per_million"],ascending=False)[cols].to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    print("\n=== P2P NOT SELECTED BY OWNER ===")
    print(eligible[eligible.fantasy_selection=="not_selected"].sort_values(["expected","points_per_million"],ascending=False)[cols].to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    print("Watchlist is indicative, not a seller commitment. Fantasy not_selected is not a real-life bench status; unknown LigaInsider data remains neutral.")
    return rows
