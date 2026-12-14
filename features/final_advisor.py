"""Final read-only decision layer. All historical fits use earlier matchdays only."""
import json
import math
from datetime import datetime, timezone, timedelta
from itertools import combinations
from statistics import mean
import numpy as np
import pandas as pd
from features.individual_points import number, ident, dt, clip, context, past_stats
from features.espn_workload import collect_workload, canonical

from features.ligainsider import load_observations, apply_observation
from features.ligainsider_html import collect_html

VERSION="final-v2-ligainsider"
FORMATIONS={(3,4,3),(3,5,2),(4,3,3),(4,4,2),(4,5,1),(5,2,3),(5,3,2),(5,4,1)}

def status_factor(p):
    status=str(p.get("availability_status","")).lower()
    note=str(p.get("availability_note","")).lower()
    if any(x in status for x in ("rotsperre","gelbsperre","gelb-rot-sperre","gesperrt","suspended","reha","nicht im team","nicht in liga","abwesend","verletzt","injured")):
        return 0.0
    if any(x in status for x in ("angeschlagen","fraglich","doubtful")) or any(x in note for x in ("misses team training","individual training","illness","krank","fehlt im training")):
        return .80
    return 1.0

def workload_features(own,opp):
    def short(w):
        if not w.get("known"):
            return 0.0
        h=number(w.get("rest_hours"))
        return clip((96-h)/48,0,1.5) if h is not None else 0.0
    return short(own),short(opp)

def features(base,opp_factor,home,form,own,opp):
    own_short,opp_short=workload_features(own,opp)
    positive=max(0,base)
    return np.array([positive*((opp_factor or 1)-1),positive*(1 if home is True else -1 if home is False else 0)*.04,
        clip(.2*form,-25,25) if form is not None else 0,positive*own_short*.06,positive*opp_short*.06],dtype=float)

def fit(rows,penalty,include_load):
    # Fit residual around Last-5, with strong shrinkage toward no adjustment.
    # Training rows only; intercept not included (team calibration separate).
    if not rows:
        return np.zeros(5)
    X=np.stack([r["x"] for r in rows])
    if not include_load:
        X[:,3:]=0
    y=np.array([r["actual"]-r["base"] for r in rows])
    w=np.linalg.solve(X.T@X+penalty*np.eye(5),X.T@y)
    # Bound coefficients to avoid unstable or implausibly large effects.
    w=np.clip(w,-1.5,1.5)
    w[3]=clip(w[3],-1.5,0)
    w[4]=clip(w[4],0,1.5)
    return w

def predict(base,x,w):
    return float(base+clip(float(x@w),-max(25,abs(base)*.35),max(25,abs(base)*.35)))

def valid_lineup(rows):
    if len(rows)!=11 or len({r["player_id"] for r in rows})!=11:
        return False
    counts=[sum(r["position"]==i for r in rows) for i in (1,2,3,4)]
    return counts[0]==1 and tuple(counts[1:]) in FORMATIONS

def optimize(rows,budget=None):
    if len(rows)<11 or len(rows)>20:
        return {}
    best={}
    for combo in combinations(rows,11):
        if not valid_lineup(combo):
            continue
        points=sum(r["expected"] for r in combo)
        risk=sum(r["risk"] for r in combo)
        conflicts=sum(1 for i,a in enumerate(combo) for b in combo[i+1:] if a["opponent"] and a["opponent"]==b["team"])
        sold=[r for r in rows if r["player_id"] not in {p["player_id"] for p in combo}]
        proceeds=sum(r["mv"] or 0 for r in sold)
        cash=budget+proceeds if budget is not None and all(r["mv"] is not None for r in sold) else None
        for label,score in (("max_points",points),("balanced",points-.15*risk-3*conflicts),("low_risk",points-.35*risk-5*conflicts),("deadline_budget",points if cash is not None and cash>=0 else None)):
            if score is not None and (label not in best or score>best[label]["score"]):
                best[label]=dict(score=score,points=points,risk=risk,conflicts=conflicts,players=[r["name"] for r in combo],
                    sell=[r["name"] for r in sold],cash_if_all_bench_sold=cash)
    return best

def run_final(conn,key,completed,get,stamp,matches,names,workload,cache,day,deadline,squad_df,market_df,archived_lineup,competition_id):
    now=dt(stamp)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS final_workload_history (
      league TEXT, season TEXT, day INTEGER, captured TEXT, payload TEXT,
      PRIMARY KEY(league,season,day));
    CREATE TABLE IF NOT EXISTS final_player_forecasts (
      league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
      player_id TEXT, selected INTEGER, expected REAL, payload TEXT,
      PRIMARY KEY(league,season,manager,day,captured,player_id));
    CREATE TABLE IF NOT EXISTS final_decisions (
      league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
      payload TEXT, PRIMARY KEY(league,season,manager,day,captured));
    """)
    conn.execute("""CREATE TABLE IF NOT EXISTS final_forecast_results (
        league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
        player_id TEXT, expected REAL, actual REAL, error REAL,
        PRIMARY KEY(league,season,manager,day,captured,player_id))""")
    for d in sorted(completed):
        saved=conn.execute("SELECT MAX(captured) FROM final_decisions WHERE league=? AND season=? AND manager=? AND day=?",(*key,d)).fetchone()[0]
        if not saved:
            continue
        try:
            payload=get(f"/leagues/{key[0]}/users/{key[2]}/teamcenter?dayNumber={d}")
            own=[u for u in payload.get("us",[]) if ident(u.get("i"))==key[2]]
            if len(own)!=1:
                continue
            official={ident(x) for x in own[0].get("lp",[]) if x is not None}
            scores={ident(x.get("i")):number(x.get("p")) for x in payload.get("lp",[])}
            for pid,pred in conn.execute("SELECT player_id,expected FROM final_player_forecasts WHERE league=? AND season=? AND manager=? AND day=? AND captured=? AND selected=1",(*key,d,saved)).fetchall():
                if pid in official and scores.get(pid) is not None:
                    y=scores[pid]
                    conn.execute("INSERT OR REPLACE INTO final_forecast_results VALUES (?,?,?,?,?,?,?,?,?)",(*key,d,saved,pid,pred,y,y-pred))
        except Exception as exc:
            print("Final results unavailable:",type(exc).__name__)
    print("\n=== FINAL PROSPECTIVE PLAYER ACCURACY ===")
    print(pd.read_sql_query("SELECT COUNT(*) AS observations,AVG(ABS(error)) AS MAE,AVG(error) AS bias FROM final_forecast_results WHERE league=? AND season=? AND manager=?",conn,params=key).to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    history=[]
    # Only historical completed matchdays; cached historical schedules use
    # actually played games, not historical injury/rotation guesses.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_expected_players'").fetchone():
        query="""SELECT h.day,h.deadline,h.teamcenter_json,e.player_id,e.expected
        FROM historical_squads h JOIN historical_expected_players e
        ON e.league=h.league AND e.season=h.season AND e.manager=h.manager AND e.day=h.day
        WHERE h.league=? AND h.season=? AND h.manager=? AND h.lineup_status='api_manager_ids_verified' ORDER BY h.day"""
        hist_load={}
        for d,cut,raw,pid,b in conn.execute(query,key).fetchall():
            if d not in completed or raw is None or number(b) is None:
                continue
            if d not in hist_load:
                saved=conn.execute("SELECT payload FROM final_workload_history WHERE league=? AND season=? AND day=?",(*key[:2],d)).fetchone()
                if saved:
                    hist_load[d]=json.loads(saved[0])
                else:
                    print(f"Historical ESPN workload ST {d}",flush=True)
                    try:
                        w,errors=collect_workload(names,matches,d,datetime.now(timezone.utc),quiet=True)
                        hist_load[d]=w
                        if not errors and w and all(x.get("known") for x in w.values()):
                            conn.execute("INSERT OR REPLACE INTO final_workload_history VALUES (?,?,?,?,?)",(*key[:2],d,stamp,json.dumps(w)))
                    except Exception:
                        hist_load[d]={}
            payload=json.loads(raw)
            own=[u for u in payload.get("us",[]) if ident(u.get("i"))==key[2]]
            if len(own)!=1 or pid not in {ident(x) for x in own[0].get("lp",[]) if x is not None}:
                continue
            p=next((x for x in payload.get("lp",[]) if ident(x.get("i"))==pid),None)
            if p is None or number(p.get("p")) is None:
                continue
            cutoff=dt(cut)
            team=ident(p.get("tid"))
            opp,home,of,kickoff=context(matches,d,cutoff,team)
            _,form,_=past_stats(cache,pid,cutoff,key[1])
            ow=hist_load[d].get(team,{})
            op=hist_load[d].get(opp,{})
            # Only use games already completed before the historical lineup deadline.
            def known_at_cut(w):
                if not w.get("known"):
                    return {}
                if any(dt(e["kickoff"])+timedelta(hours=3)>cutoff for e in w.get("events",[])):
                    return {}
                return w
            ow,op=known_at_cut(ow),known_at_cut(op)
            history.append(dict(day=d,base=float(b),actual=float(p["p"]),x=features(float(b),of,home,form,ow,op),
                                load_known=bool(ow.get("known") and op.get("known"))))
    # Incorporate genuinely archived observations for later rounds (not current data).
    existing_days={r["day"] for r in history}
    for d,raw,y in conn.execute("""SELECT f.day,f.payload,r.actual FROM final_forecast_results r
        JOIN final_player_forecasts f ON f.league=r.league AND f.season=r.season AND f.manager=r.manager AND f.day=r.day AND f.captured=r.captured AND f.player_id=r.player_id
        WHERE r.league=? AND r.season=? AND r.manager=?""",key):
        if d in existing_days or d not in completed:
            continue
        p=json.loads(raw)
        x=p.get("context_features")
        if isinstance(x,list) and len(x)==5 and all(number(v) is not None for v in x) and number(p.get("raw")) is not None:
            history.append(dict(day=d,base=p["raw"],actual=y,x=np.array(x),load_known=p.get("workload_known",False)))
    # Compare candidate ridge strengths on exactly the same observations.
    candidates=[("raw",None,False),("ridge_context",12000,False),("ridge_espn",12000,True),("ridge_espn_strong",48000,True)]
    days=sorted({r["day"] for r in history})
    scores={name:[] for name,_,_ in candidates}
    for d in days:
        current=[r for r in history if r["day"]==d]
        earlier=[r for r in history if r["day"]<d and max((m["date"] for m in matches if m["day"]==r["day"]),default=now)+timedelta(hours=3)<min((m["date"] for m in matches if m["day"]==d),default=now)]
        if len({r["day"] for r in earlier})<4:
            continue
        for label,penalty,use_load in candidates:
            w=fit(earlier,penalty,use_load) if penalty else np.zeros(5)
            scores[label].extend(abs(r["actual"]-predict(r["base"],r["x"],w)) for r in current)
    mae={n:mean(v) for n,v in scores.items() if v}
    chosen=min(mae,key=mae.get) if len(days)>=8 and mae else "raw"
    _,penalty,use_load=next(c for c in candidates if c[0]==chosen)
    w=fit(history,penalty,use_load) if penalty else np.zeros(5)
    print("\n=== FINAL POINT MODEL WALK-FORWARD ===")
    print(pd.DataFrame([dict(model=n,observations=len(scores[n]),MAE=mae.get(n)) for n,_,_ in candidates]).to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    print(f"Selected={chosen}; historical observations={len(history)}; ESPN both teams known={sum(r['load_known'] for r in history)}; weights={w.round(3).tolist()}")
    print("Retrospective selection, no independent holdout; live injury and rotation factors are conservative assumptions.")
    if archived_lineup is None or day is None:
        return
    selected={ident(p["player_id"]) for p in archived_lineup.to_dict("records")}
    reference=conn.execute("SELECT baseline,expected FROM point_forecasts WHERE league=? AND season=? AND manager=? AND day=? AND captured=? AND selected=1",(*key,day,stamp)).fetchone()
    scale=clip(reference[1]/reference[0],.4,1.5) if reference and reference[0]>0 else 1.0
    # Apply team calibration to the raw component; avoid stacking full
    # unvalidated contextual/participation uplift on top of it.
    try:
        observations=collect_html(day, now, matches, names, get, competition_id)
    except Exception as exc:
        print(f"LigaInsider HTML unavailable ({type(exc).__name__}); baseline remains available.")
        observations={}
    observations.update(load_observations(day, now))
    all_rows=[]
    name_to_team={canonical(n):t for t,n in names.items()}
    # Selected snapshot is authoritative for points and membership; use full roster metadata where available.
    selected_rows={ident(p["player_id"]):p for p in archived_lineup.to_dict("records")}
    for group,frame in (("squad",squad_df),("market",market_df)):
        if frame is None or frame.empty:
            continue
        seen=set()
        for p in frame.to_dict("records"):
            pid=ident(p.get("player_id"))
            if not pid or pid in seen or (group=="market" and pid in {r["player_id"] for r in all_rows}):
                continue
            seen.add(pid)
            if group=="squad" and pid in selected_rows:
                p={**selected_rows[pid],**p}
            team=ident(p.get("team_id"))
            if team not in names:
                team=name_to_team.get(canonical(p.get("team_name")))
            base=number(p.get("last5_avg_points"))
            source="last5"
            if base is None:
                base=number(p.get("season_avg_points"))
                source="season"
            if base is None:
                base=number(selected_rows.get(pid,{}).get("expected_points"))
                if base is None:
                    base=40.0
                source="fallback"
            opp,home,of,kickoff=context(matches,day,now,team)
            hp,form,vol=past_stats(cache,pid,now,key[1])
            ow,op=workload.get(team,{}),workload.get(opp,{})
            x=features(base,of,home,form,ow,op)
            adjusted=predict(base,x,w)
            availability=status_factor(p)
            prob=number(p.get("start_11_est_pct"))
            # A recent minutes rate is not a calibrated start probability;
            # only downweight a deterioration relative to longer history.
            rotation=1.0
            if prob is not None and hp is not None:
                rotation=clip((.5+.5*prob/100)/(.5+.5*hp),.7,1.0)
            observation=observations.get(pid)
            if observation and canonical(observation['team']) != canonical(names.get(team, p.get('team_name'))):
                observation=None
            baseline_availability,baseline_rotation=availability,rotation
            availability,rotation=apply_observation(availability,rotation,observation)
            unadjusted=base*scale+(adjusted-base)*.5
            baseline_expected=0.0 if baseline_availability==0 else unadjusted*baseline_availability*baseline_rotation if unadjusted>=0 else unadjusted
            expected=0.0 if availability==0 else unadjusted*availability*rotation if unadjusted>=0 else unadjusted
            mv=number(p.get("mv"))
            ask=number(p.get("listing_price"))
            growth=number(p.get("predicted_mv_target"))
            risk=(vol if vol is not None else 60)+(1-availability)*80+(1-rotation)*50
            row=dict(player_id=pid,name=str(p.get("last_name") or pid),group=group,team=team,opponent=opp,
                     position=int(number(p.get("position")) or 0),raw=base,source=source,expected=round(expected,2),context_features=x.tolist(),
                     risk=round(risk,2),mv=mv,listing_price=ask,daily_mv_change=growth,
                     points_per_million=round(expected/(mv/1e6),2) if mv and mv>0 else None,
                     points_per_asking_million=round(expected/(ask/1e6),2) if ask and ask>0 else None,
                     availability=availability,rotation=rotation,workload_known=bool(ow.get("known")),
                     own_rest=number(ow.get("rest_hours")),opponent_rest=number(op.get("rest_hours")),
                     selected=pid in selected,model=chosen,scale=scale,ligainsider=observation,
                     baseline_availability=baseline_availability,baseline_rotation=baseline_rotation,
                     baseline_expected=round(baseline_expected,2),ligainsider_delta=round(expected-baseline_expected,2))
            all_rows.append(row)
            conn.execute("INSERT OR IGNORE INTO final_player_forecasts VALUES (?,?,?,?,?,?,?,?,?)",(*key,day,stamp,pid,int(pid in selected),row["expected"],json.dumps(row,allow_nan=False)))
    # Other managers: read-only context for P2P candidates; never mix into own XI.
    if observations:
        print("\n=== LIGAINSIDER OPPONENT CONTEXT ===")
        try:
            managers=get(f"/leagues/{key[0]}/ranking").get("us",[])
            for manager in managers:
                mid=ident(manager.get("i"))
                if not mid or mid==key[2]:
                    continue
                try:
                    roster=get(f"/leagues/{key[0]}/managers/{mid}/squad").get("it")
                    if not isinstance(roster,list):
                        raise ValueError("unrecognized roster")
                    for player in roster:
                        pid=ident(player.get("i"))
                        observation=observations.get(pid)
                        if not observation:
                            continue
                        team=names.get(ident(player.get("tid")),player.get("tn"))
                        if not team or canonical(team)!=canonical(observation["team"]):
                            continue
                        print(json.dumps(dict(manager=manager.get("n"),player_id=pid,
                            name=player.get("ln"),ligainsider=observation),ensure_ascii=False))
                except Exception as exc:
                    print(f"LigaInsider opponent context unavailable ({type(exc).__name__})")
        except Exception as exc:
            print(f"LigaInsider opponent roster lookup unavailable ({type(exc).__name__})")
    own=[r for r in all_rows if r["group"]=="squad"]
    market=[r for r in all_rows if r["group"]=="market"]
    budget=None
    try:
        budget=number(get(f"/leagues/{key[0]}/me/budget").get("b"))
    except Exception:
        pass
    plans=optimize(own,budget)
    actual_selected=[r for r in own if r["selected"]]
    total=sum(r["expected"] for r in actual_selected)
    print("\n=== LIGAINSIDER CONTEXT ===")
    for r in all_rows:
        if r["ligainsider"]:
            print(json.dumps({k:r[k] for k in ("player_id","name","ligainsider","baseline_availability","baseline_rotation","availability","rotation","baseline_expected","expected","ligainsider_delta")},ensure_ascii=False))
    print("\n=== FINAL SQUAD POINTS ===")
    cols=["name","position","raw","expected","risk","availability","rotation","own_rest","opponent_rest","mv","points_per_million","selected"]
    if own:
        print(pd.DataFrame(own).sort_values("expected",ascending=False)[cols].to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    print(f"ST {day}: selected forecast={total:.1f}; selected coverage={len(actual_selected)}/{len(selected)}; reference={reference[1] if reference else None}; balance={budget}")
    print("\n=== FINAL LINEUP RECOMMENDATIONS ===")
    for label,plan in plans.items():
        print(label,json.dumps(plan,ensure_ascii=False))
    print("Deadline scenario assumes all unselected players sold at current MV; pending bids, fees and future MV changes not included. Verify actual cash before deadline.")
    print("\n=== FINAL TRANSFER WATCHLIST ===")
    if market:
        df=pd.DataFrame(market)
        print(df.sort_values(["expected","points_per_asking_million"],ascending=False)[["name","position","expected","listing_price","mv","daily_mv_change","points_per_asking_million","availability","risk"]].to_string(index=False,float_format=lambda x:f"{x:.2f}"))
    else:
        print("Market dataframe unavailable; existing market report remains active.")
    # Empirical reference model error band, not a coverage guarantee.
    errors=[]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_squads'").fetchone():
        rows=conn.execute("""SELECT h.day,h.baseline,p.points FROM historical_squads h JOIN matchday_points p
           ON p.league=h.league AND p.season=h.season AND p.manager=h.manager AND p.day=h.day
           WHERE h.league=? AND h.season=? AND h.manager=? AND h.day<? AND h.lineup_status='api_manager_ids_verified'
           AND h.baseline>0 ORDER BY h.day""",(*key,day)).fetchall()
        for i in range(4,len(rows)):
            prev=rows[i-3:i]
            errors.append(rows[i][2]-rows[i][1]*sum(r[2] for r in prev)/sum(r[1] for r in prev))
    band=[round(total+float(np.quantile(errors,q)),1) for q in (.1,.9)] if len(errors)>=5 else None
    print(f"Indicative historical reference residual band={band}; n={len(errors)}; not a calibrated probability interval.")
    decision=dict(version=VERSION,model=chosen,reference=reference[1] if reference else None,expected=total,band=band,plans=plans,budget=budget)
    conn.execute("INSERT OR IGNORE INTO final_decisions VALUES (?,?,?,?,?,?)",(*key,day,stamp,json.dumps(decision,allow_nan=False)))
