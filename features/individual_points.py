"""Experimental individual points model. Read-only Kickbase requests.
Historical tests use only prior completed fixtures and player observations.
Live-only context is never substituted into historical tests.
"""
import json
import math
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone
from statistics import mean, pstdev
from collections import defaultdict
import pandas as pd

def number(x):
    try:
        v=float(x)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError):
        return None

def ident(x):
    if isinstance(x,dict):
        x=x.get("i")
    n=number(x)
    return str(int(n)) if n is not None and n.is_integer() else str(x or "")

def dt(x):
    return datetime.fromisoformat(str(x).replace("Z","+00:00")).astimezone(timezone.utc)

def clip(x,lo,hi):
    return max(lo,min(hi,x))

def fixtures(schedule):
    rows=[]
    for group in schedule.get("it",[]):
        for m in group.get("it",[]):
            try:
                rows.append(dict(day=int(m["day"]), date=dt(m["dt"]), home=ident(m["t1"]),
                    away=ident(m["t2"]), hg=number(m.get("t1g")), ag=number(m.get("t2g")),
                    finished=str(m.get("st"))=="2"))
            except (KeyError,ValueError,TypeError):
                continue
    return rows

def context(matches, day, cutoff, team):
    f=[m for m in matches if m["day"]==day and team in (m["home"],m["away"])]
    if len(f)!=1:
        return None,None,None,None
    m=f[0]
    home=team==m["home"]
    opp=m["away"] if home else m["home"]
    points=defaultdict(list)
    for g in matches:
        if not g["finished"] or g["date"]+timedelta(hours=3)>cutoff or g["hg"] is None or g["ag"] is None:
            continue
        a,b=g["hg"],g["ag"]
        points[g["home"]].append(3 if a>b else 1 if a==b else 0)
        points[g["away"]].append(3 if b>a else 1 if a==b else 0)
    # Shrink early-season opponent rating toward 1.4 points per game.
    pp=points[opp]
    strength=(sum(pp)+4*1.4)/(len(pp)+4)
    factor=clip(1+0.12*(1.4-strength),0.8,1.2)
    return opp,home,factor,m["date"]

def read_cache():
    if not Path("player_data_total.db").is_file():
        return {}
    with sqlite3.connect("file:player_data_total.db?mode=ro",uri=True) as db:
        data=pd.read_sql_query("SELECT player_id,md,p,mp FROM player_data_1d WHERE md IS NOT NULL",db)
    data["md"]=pd.to_datetime(data.md,errors="coerce",utc=True)
    data["p"]=pd.to_numeric(data.p,errors="coerce")
    data["mp"]=pd.to_numeric(data.mp.astype(str).str.extract(r"(\d+)",expand=False),errors="coerce")
    data=data.dropna(subset=["md","p"]).drop_duplicates(["player_id","md"],keep="last").sort_values("md")
    return {ident(k):v for k,v in data.groupby("player_id")}

def past_stats(cache,pid,cutoff,season):
    p=cache.get(pid)
    if p is None:
        return None,None,None
    p=p[(p.md+pd.Timedelta(hours=36)<cutoff)&(p.md>=pd.Timestamp(f"{season}-08-01",tz="UTC"))].tail(10)
    if p.empty:
        return None,None,None
    minutes=p.mp.dropna()
    probability=float((minutes>=60).mean()) if len(minutes)>=3 else None
    form=float(p.p.tail(3).mean()-p.p.mean()) if len(p)>=5 else None
    volatility=float(p.p.std(ddof=0)) if len(p)>=3 else None
    return probability,form,volatility

def components(base, opp_factor, home, prob, form, historical_prob=None, availability=1.0, workload=1.0):
    # The baseline already includes prior playing-time risk. Apply only changes
    # relative to the historical rate when both estimates exist.
    opp=opp_factor if opp_factor is not None else 1.0
    venue=1.04 if home is True else .96 if home is False else 1.0
    participation=1.0
    if prob is not None and historical_prob is not None:
        participation=clip((.35+.65*prob)/(.35+.65*historical_prob),.45,1.35)
    trend=clip(.2*form,-25,25) if form is not None else 0.0
    # Multipliers apply to positive scoring potential, not negative points.
    def adjust(v,f):
        return v*f if v>=0 else v
    combined=adjust(base+trend,opp*venue*participation)
    if availability==0:
        combined=0.0
    else:
        combined=adjust(combined,availability*workload)
    return dict(raw=base,opponent=adjust(base,opp),venue=adjust(base,venue),
                form=base+trend,context=adjust(base+trend,opp*venue),combined=combined,
                opponent_factor=opp,venue_factor=venue,participation_factor=participation,
                availability_factor=availability,workload_factor=workload)

def run_individual_model(conn,key,completed,get,stamp,schedule,competition_id,archived_lineup,day,deadline,squad_df=None,market_df=None):
    matches=fixtures(schedule)
    try:
        cache=read_cache()
    except Exception as exc:
        print("Individual cache unavailable:",type(exc).__name__)
        cache={}
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS individual_point_forecasts (
      league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
      player_id TEXT, name TEXT, expected REAL, raw REAL, context_json TEXT,
      PRIMARY KEY(league,season,manager,day,captured,player_id));
    CREATE TABLE IF NOT EXISTS individual_point_results (
      league TEXT, season TEXT, manager TEXT, day INTEGER, captured TEXT,
      player_id TEXT, expected REAL, actual REAL, error REAL,
      PRIMARY KEY(league,season,manager,day,captured,player_id));
    """)
    # Backtest on official historical lineups; never read current injury status,
    # live participation estimates, current team or European schedule for old rounds.
    models=("raw","opponent","venue","form","context")
    tests=[]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_expected_players'").fetchone():
        query="""SELECT h.day,h.deadline,h.teamcenter_json,e.player_id,e.expected
        FROM historical_squads h JOIN historical_expected_players e
        ON e.league=h.league AND e.season=h.season AND e.manager=h.manager AND e.day=h.day
        WHERE h.league=? AND h.season=? AND h.manager=? AND h.lineup_status='api_manager_ids_verified'"""
        for d,cut,raw,pid,b in conn.execute(query,key):
            if d not in completed or raw is None or number(b) is None:
                continue
            payload=json.loads(raw)
            own=[u for u in payload.get("us",[]) if ident(u.get("i"))==key[2]]
            if len(own)!=1 or pid not in {ident(x) for x in own[0].get("lp",[]) if x is not None}:
                continue
            p=next((x for x in payload.get("lp",[]) if ident(x.get("i"))==pid),None)
            if p is None or number(p.get("p")) is None:
                continue
            cutoff=dt(cut)
            team=ident(p.get("tid"))
            opp,home,factor,_=context(matches,d,cutoff,team)
            _,form,_=past_stats(cache,pid,cutoff,key[1])
            pred=components(b,factor,home,None,form)
            tests.append((d,float(p["p"]),pred))
    print("\n=== INDIVIDUAL MODEL HISTORICAL TEST ===")
    print(pd.DataFrame([dict(model=m,players=len(tests),MAE=round(mean(abs(y-p[m]) for _,y,p in tests),2) if tests else None) for m in models]).to_string(index=False,float_format=lambda x: f"{x:.2f}"))
    print("Retrospective fixed-factor test; live-only inputs not backtested. No independent holdout.")
    # Realized player points for last archived pre-deadline forecast, only if selected.
    for d in sorted(completed):
        saved=conn.execute("""SELECT MAX(captured) FROM individual_point_forecasts
            WHERE league=? AND season=? AND manager=? AND day=?""",(*key,d)).fetchone()[0]
        if not saved:
            continue
        if conn.execute("SELECT 1 FROM individual_point_results WHERE league=? AND season=? AND manager=? AND day=? AND captured=?",(*key,d,saved)).fetchone():
            continue
        try:
            payload=get(f"/leagues/{key[0]}/users/{key[2]}/teamcenter?dayNumber={d}")
            own=[u for u in payload.get("us",[]) if ident(u.get("i"))==key[2]]
            if len(own)!=1:
                continue
            official={ident(x) for x in own[0].get("lp",[]) if x is not None}
            scores={ident(x.get("i")):number(x.get("p")) for x in payload.get("lp",[])}
            for pid,pred in conn.execute("""SELECT player_id,expected FROM individual_point_forecasts
                    WHERE league=? AND season=? AND manager=? AND day=? AND captured=?""",(*key,d,saved)):
                if pid in official and scores.get(pid) is not None:
                    actual=scores[pid]
                    conn.execute("INSERT OR REPLACE INTO individual_point_results VALUES (?,?,?,?,?,?,?,?,?)",(*key,d,saved,pid,pred,actual,actual-pred))
        except Exception as exc:
            print("Individual results unavailable:",type(exc).__name__)
    print("\n=== INDIVIDUAL FORECAST ACCURACY ===")
    print(pd.read_sql_query("""SELECT player_id,COUNT(*) AS matches,AVG(ABS(error)) AS MAE,AVG(error) AS bias
        FROM individual_point_results WHERE league=? AND season=? AND manager=? GROUP BY player_id""",conn,params=key).to_string(index=False))
    if archived_lineup is None or day is None or deadline is None:
        return
    try:
        squad=get(f"/leagues/{key[0]}/squad").get("it",[])
        live={ident(p.get("i")):p for p in squad}
    except Exception:
        live={}
    workload={}
    names={}
    try:
        from features.espn_workload import collect_workload
        table=get(f"/competitions/{competition_id}/table").get("it",[])
        names={ident(t["tid"]):t["tn"] for t in table if t.get("tid") and t.get("tn")}
        if not names:
            raise ValueError("missing club names")
        workload,failures=collect_workload(names,matches,day,datetime.now(timezone.utc))
        print("\n=== ESPN WORKLOAD BY CLUB ===")
        print(pd.DataFrame([dict(team=names.get(t,t),**{k:v for k,v in w.items() if k!="events"}) for t,w in workload.items()]).to_string(index=False,float_format=lambda x:f"{x:.1f}"))
    except Exception as exc:
        print("ESPN workload unavailable:",type(exc).__name__,str(exc))
    results=[]
    for _,p in archived_lineup.iterrows():
        pid=ident(p.get("player_id"))
        meta=live.get(pid,{})
        team=ident(meta.get("tid") or p.get("team_id"))
        name=str(p.get("last_name",pid))
        base=number(p.get("expected_points"))
        if base is None:
            base=40.0
        opp,home,factor,kickoff=context(matches,day,deadline,team)
        hist_prob,form,vol=past_stats(cache,pid,deadline,key[1])
        prob=number(p.get("start_11_est_pct"))
        prob=clip(prob/100,0,1) if prob is not None else None
        status=str(p.get("availability_status","")).lower()
        # Explicit confirmed absence only; uncertain injury notes stay neutral.
        absent=any(x in status for x in ("gesperrt","suspended","ausgeschlossen","ruled out")) or status.strip() in ("verletzt","injured")
        # No double counting: absence zero overrides playing time factor.
        availability=0.0 if absent else 1.0
        own_load=workload.get(team,{})
        opp_load=workload.get(opp,{})
        rest=number(own_load.get("rest_hours"))
        load=0.94 if own_load.get("known") and rest is not None and 0<=rest<72 else 1.0
        factors=components(base,factor,home,prob,form,hist_prob,availability,load)
        # Compare live enhanced model separately; do not claim calibration improves it.
        row=dict(player_id=pid,name=name,team=team,opponent_team=opp,home=home,
                 start60_pct=prob*100 if prob is not None else None,
                 historical60_pct=hist_prob*100 if hist_prob is not None else None,
                 availability_status=status,workload_known=bool(own_load.get("known")),
                 rest_hours=rest,own_workload=own_load,opponent_workload=opp_load,
                 opponent_rest_hours=number(opp_load.get("rest_hours")),
                 played_7d=own_load.get("played_7d"),scheduled_7d=own_load.get("scheduled_7d"),
                 extra_7d=own_load.get("extra_7d"),volatility=vol,**factors)
        results.append(row)
    for r in results:
        r["opposing_teammates"]=sum(1 for q in results if r["opponent_team"] and q["team"]==r["opponent_team"])
        # Conflicts affect portfolio risk, not the mathematical sum of expectations.
        r["conflict_risk"]="opposing squads" if r["opposing_teammates"] else "none"
        conn.execute("INSERT OR IGNORE INTO individual_point_forecasts VALUES (?,?,?,?,?,?,?,?,?,?)",
            (*key,day,stamp,r["player_id"],r["name"],round(r["combined"],1),r["raw"],json.dumps(r,allow_nan=False)))
    print("\n=== INDIVIDUAL MATCHDAY FORECAST (EXPERIMENTAL) ===")
    cols=["name","raw","combined","opponent_factor","venue_factor","start60_pct","participation_factor","availability_factor","workload_factor","workload_known","rest_hours","played_7d","scheduled_7d","extra_7d","opponent_rest_hours","opposing_teammates"]
    print(pd.DataFrame(results)[cols].to_string(index=False,float_format=lambda x: f"{x:.3f}"))
    print(f"ST {day}: enhanced experimental total={sum(r['combined'] for r in results):.1f}; raw={sum(r['raw'] for r in results):.1f}")
    pairs=sum(r["opposing_teammates"] for r in results)//2
    print(f"Opposing player pairs: {pairs}; not deducted from mean. Workload unknown for {sum(not r['workload_known'] for r in results)} players.")
    print("Use calibrated baseline as primary until prospective enhanced model is validated.")
    print("Fixture context missing for",sum(r["home"] is None for r in results),"players; historical participation missing for",sum(r["historical60_pct"] is None for r in results),"players.")

    try:
        from features.final_advisor import run_final
        run_final(conn,key,completed,get,stamp,matches,names,workload,cache,day,deadline,squad_df,market_df,archived_lineup,competition_id)
    except Exception as exc:
        print(f"Final advisor unavailable: {type(exc).__name__}: {exc}")
