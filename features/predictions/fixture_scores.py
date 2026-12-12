"""Read-only, position-aware three-fixture scoring and local sensitivity analysis.

High scores mean favourable matches, not a probability of a player's success.
No winter-break cutoff; each fixture and its input scores remain in the report.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import product
import math
import json
from pathlib import Path
import tempfile
import time
import re
import unicodedata
import pandas as pd
import requests
from kickbase_api.config import BASE_URL, get_json_with_token
from features.predictions.availability import decode_status

# Keep the position criterion distinct from the actual player position (1–4).
CRITERIA = ("table", "injury", "form", "workload", "position_score")
STANDARD = (30, 20, 20, 15, 15)
RANGES = ((25,35),(15,25),(15,25),(10,20),(10,20))
FIXTURE_WEIGHTS = (50,30,20)
VARIANTS = tuple(w for w in product(*(range(a,b+1,5) for a,b in RANGES)) if sum(w)==100)
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"
EXTRA = ("ger.dfb_pokal","uefa.champions","uefa.europa","uefa.europa.conf")

def num(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (ValueError,TypeError):
        return None

def clamp(x):
    return min(100,max(0,x))

def stamp(value):
    if not isinstance(value,str):
        return None
    try:
        x = datetime.fromisoformat(value.replace("Z","+00:00"))
        return x if x.tzinfo else None
    except ValueError:
        return None

def weighted(values, weights):
    available = [(num(v),w) for v,w in zip(values,weights) if num(v) is not None]
    denom = sum(w for _,w in available)
    return sum(v*w for v,w in available)/denom if denom else None

def parse_matches(payload):
    rows = []
    seen = set()
    for day in payload["it"]:
        for m in day["it"]:
            dt = stamp(m.get("dt"))
            mid = m.get("mi")
            if dt is None or mid is None or not m.get("t1") or not m.get("t2"):
                continue
            if str(mid) in seen:
                continue
            seen.add(str(mid))
            rows.append(dict(id=str(mid), date=dt, home=str(m["t1"]), away=str(m["t2"]),
                             day=m.get("day",day.get("day")), status=m.get("st"),
                             hg=num(m.get("t1g")), ag=num(m.get("t2g"))))
    return sorted(rows,key=lambda m:m["date"])

def next_matches(matches, team, now):
    return [m for m in matches if m["date"]>now and str(m["status"])=="0"
            and team in (m["home"],m["away"])][:3]

def finished(matches, team, now):
    return [m for m in matches if m["date"]<=now and str(m["status"])=="2"
            and m["hg"] is not None and m["ag"] is not None
            and team in (m["home"],m["away"])]

def goals(m,team):
    return (m["hg"],m["ag"]) if m["home"]==team else (m["ag"],m["hg"])

def form_data(matches,team,now):
    recent = finished(matches,team,now)[-5:]
    if not recent:
        return None,None
    pts=sum(3 if a>b else 1 if a==b else 0 for a,b in (goals(m,team) for m in recent))
    return pts, len(recent)

def injury_score(profile):
    # AP-weighted share of affected active squad. Doubts count half, hard
    # absences full. Departed/non-league players excluded, unknown not healthy.
    items=profile.get("it")
    if not isinstance(items,list) or not items:
        return None,0,0,None
    total=affected=0.0
    known=eligible=0
    for p in items:
        raw=num(p.get("st"))
        if raw is not None and raw.is_integer() and int(raw)&(64|128):
            continue
        eligible+=1
        if raw is None or not raw.is_integer() or raw<0 or int(raw)&~511:
            continue
        known+=1
        weight=max(20,num(p.get("ap")) or 20)
        total+=weight
        code=int(raw)
        affected+=weight*(1 if code&(1|4|8|16|32|256) else 0.5 if code&2 else 0)
    if not eligible or known/eligible<0.8 or not total:
        return None,known,eligible,None
    share=affected/total
    return clamp(share*400),known,eligible,share

def normalize(name):
    name=unicodedata.normalize("NFKD",str(name or "").casefold().replace("ß","ss"))
    return re.sub(r"[^a-z0-9]","",name)

# Explicit aliases, never fuzzy matching by arbitrary substring.
ALIASES = (
    ("Bayern","Bayern Munich","Bayern München","FC Bayern München"),
    ("Dortmund","Borussia Dortmund","BVB"),
    ("Leipzig","RB Leipzig","RasenBallsport Leipzig"),
    ("Leverkusen","Bayer Leverkusen","Bayer 04 Leverkusen"),
    ("Frankfurt","Eintracht Frankfurt"),
    ("Stuttgart","VfB Stuttgart"),
    ("Freiburg","SC Freiburg"),
    ("Mainz","Mainz 05","1. FSV Mainz 05","FSV Mainz 05"),
    ("Augsburg","FC Augsburg"),
    ("Hoffenheim","TSG Hoffenheim","TSG 1899 Hoffenheim"),
    ("Bremen","Werder Bremen","SV Werder Bremen"),
    ("Union Berlin","1. FC Union Berlin","FC Union Berlin"),
    ("M'gladbach","Gladbach","Borussia Mönchengladbach","Borussia Monchengladbach","Borussia M'Gladbach"),
    ("Köln","Cologne","FC Cologne","1. FC Köln","FC Köln"),
    ("Hamburg","Hamburger SV","HSV"),
    ("Schalke","Schalke 04","FC Schalke 04"),
    ("Paderborn","SC Paderborn","SC Paderborn 07"),
    ("Elversberg","SV Elversberg","SV 07 Elversberg"),
    ("Wolfsburg","VfL Wolfsburg"),("Heidenheim","1. FC Heidenheim","FC Heidenheim"),
    ("St. Pauli","FC St. Pauli"),("Kiel","Holstein Kiel"),
    ("Bochum","VfL Bochum"),("Düsseldorf","Fortuna Düsseldorf"),
)
_ALIAS={normalize(n):normalize(group[0]) for group in ALIASES for n in group}
def canonical(name):
    n=normalize(name)
    return _ALIAS.get(n,n)

ESPN_LIMIT = 1000
ESPN_CACHE_TTL = 3600

class ESPNTruncated(ValueError):
    """The scoreboard response may omit events."""

def _scoreboard_payload(league, dates):
    # Public data only; never send Kickbase credentials or identifiers.
    cache_dir = Path(tempfile.gettempdir()) / "kickbase-espn-scoreboard-v2"
    cache_file = cache_dir / f"{league}-{dates}.json"
    try:
        if time.time() - cache_file.stat().st_mtime < ESPN_CACHE_TTL:
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("events"), list):
                return payload
    except (OSError, ValueError):
        pass
    for attempt in range(2):
        try:
            response = requests.get(f"{ESPN}/{league}/scoreboard",
                                    params={"dates": dates, "limit": ESPN_LIMIT}, timeout=8)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
                raise ValueError(f"{league} dates={dates}: missing events array")
            return payload
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            body = (exc.response.text or "")[:200] if exc.response is not None else ""
            retry_after = exc.response.headers.get("Retry-After") if exc.response is not None else None
            print(f"ESPN {league} dates={dates}: HTTP {status} {body}", flush=True)
            if attempt or status not in (429, 500, 502, 503, 504):
                raise
            try:
                delay = float(retry_after) if retry_after else 1.0
            except ValueError:
                raise exc
            if not 0 <= delay <= 2:
                raise
            time.sleep(delay)
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
            time.sleep(1)

def _cache_scoreboard(league, dates, payload):
    try:
        cache_dir = Path(tempfile.gettempdir()) / "kickbase-espn-scoreboard-v2"
        cache_dir.mkdir(parents=True, exist_ok=True)
        target = cache_dir / f"{league}-{dates}.json"
        # Cache hits must not extend the TTL indefinitely.
        try:
            if (time.time() - target.stat().st_mtime < ESPN_CACHE_TTL
                    and json.loads(target.read_text(encoding="utf-8")) == payload):
                return
        except (OSError, ValueError):
            pass
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache_dir,
                                         delete=False) as handle:
            tmp = Path(handle.name)
            json.dump(payload, handle)
        tmp.replace(target)
    except (OSError, ValueError):
        pass

def espn_events(league, dates):
    payload = _scoreboard_payload(league, dates)
    events = payload["events"]
    count = num(payload.get("count"))
    if len(events) >= ESPN_LIMIT or (count is not None and count > len(events)):
        raise ESPNTruncated(f"{league} dates={dates}: potentially truncated ({len(events)} events, count={count})")
    rows=[]
    for event in events:
        dt=stamp(event.get("date"))
        if dt is None or not event.get("id"):
            raise ValueError("Invalid ESPN match date/id")
        comps=event.get("competitions",[])
        if len(comps)!=1:
            raise ValueError("Unexpected ESPN competition schema")
        comp=comps[0]
        if comp.get("status",{}).get("type",{}).get("name") in ("STATUS_CANCELED","STATUS_POSTPONED"):
            continue
        sides=comp.get("competitors",[])
        if len(sides)!=2:
            raise ValueError("Missing ESPN teams")
        teams=[]
        for side in sides:
            t=side.get("team",{})
            if t.get("id") is None:
                raise ValueError("Missing ESPN team ID")
            names={canonical(t.get(k)) for k in ("displayName","shortDisplayName","name") if t.get(k)}
            teams.append((str(t["id"]),names))
        rows.append((str(event["id"]),dt,teams))
    _cache_scoreboard(league, dates, payload)
    return rows

def _fallback_allowed(exc):
    return isinstance(exc, ESPNTruncated) or (
        isinstance(exc, requests.HTTPError) and exc.response is not None
        and exc.response.status_code == 400
    )

def espn_window(league, lo, hi):
    """Use supported calendar periods; never send a hyphenated date range.

    Split a failed/truncated year into the relevant months, then days.
    Do not substitute an empty list for a failed source.
    """
    first = lo.date() - timedelta(days=1)
    last = hi.date() + timedelta(days=1)
    rows = {}
    def add(items):
        for row in items:
            if lo <= row[1] <= hi:
                rows[row[0]] = row
    for year in range(first.year, last.year + 1):
        try:
            add(espn_events(league, str(year)))
            continue
        except (requests.HTTPError, ESPNTruncated) as exc:
            if not _fallback_allowed(exc):
                raise
            print(f"ESPN {league} year={year}: trying smaller periods ({exc})", flush=True)
        begin = max(first, datetime(year, 1, 1).date())
        finish = min(last, datetime(year, 12, 31).date())
        for month in range(begin.month, finish.month + 1):
            try:
                add(espn_events(league, f"{year:04d}{month:02d}"))
                continue
            except (requests.HTTPError, ESPNTruncated) as exc:
                if not _fallback_allowed(exc):
                    raise
                print(f"ESPN {league} month={year:04d}{month:02d}: trying days ({exc})", flush=True)
            day = max(begin, datetime(year, month, 1).date())
            while day <= finish and day.month == month:
                add(espn_events(league, day.strftime("%Y%m%d")))
                day += timedelta(days=1)
    return sorted(rows.values(), key=lambda row: (row[1], row[0]))

def external_schedule(names, fixtures):
    if not fixtures:
        return {},[],[]
    lo=min(m["date"] for m in fixtures)-timedelta(days=8)
    hi=max(m["date"] for m in fixtures)
    def safe(league):
        try:
            return league,espn_window(league,lo,hi),None
        except Exception as exc:
            return league,[],f"{type(exc).__name__}: {str(exc)[:300]}"
    with ThreadPoolExecutor(max_workers=5) as pool:
        results=list(pool.map(safe,("ger.1",)+EXTRA))
    failures=[f"{l}:{e}" for l,_,e in results if e]
    mapping={}
    league_rows=results[0][1]
    for tid,name in names.items():
        matches={eid for _,_,teams in league_rows for eid,aliases in teams
                 if canonical(name) in aliases}
        if len(matches)==1:
            mapping[tid]=next(iter(matches))
    # If two German clubs resolve to the same ESPN team ID, discard both.
    mapping={k:v for k,v in mapping.items() if list(mapping.values()).count(v)==1}
    extra=[(l,mid,dt,{eid for eid,_ in teams}) for l,rows,e in results[1:] for mid,dt,teams in rows]
    return mapping,extra,failures

def workload(matches, team, kickoff, mapping, extra, failures):
    start=kickoff-timedelta(days=7)
    league_count=sum(start<=m["date"]<kickoff and team in (m["home"],m["away"])
                     and str(m["status"]) in ("0","1","2") for m in matches)
    if failures or team not in mapping:
        return None,league_count,None
    other=len({(l,mid) for l,mid,dt,teams in extra if start<=dt<kickoff and mapping[team] in teams})
    # 1 previous match = 33.3, 2 = 66.7, 3+ = 100. Higher burden favours our player.
    return clamp((league_count+other)*100/3),league_count,other

def position_score(matches, opponent, pos, now):
    # Season Bundesliga goals per match as an explicit positional proxy.
    # GK/DEF favour weaker opposing attack (clean-sheet potential);
    # MF mixes attacking/defensive weakness; FWD favours goals conceded.
    history=finished(matches,opponent,now)
    if not history or pos not in (1,2,3,4):
        return None,None,None
    gf=sum(goals(m,opponent)[0] for m in history)/len(history)
    ga=sum(goals(m,opponent)[1] for m in history)/len(history)
    attack_weak=clamp(100*(1-gf/3))
    defence_weak=clamp(100*ga/3)
    return (attack_weak if pos in (1,2) else (attack_weak+defence_weak)/2 if pos==3 else defence_weak),gf,ga

def summarize_scores(matrix):
    """Same five criterion weights used across three fixtures, 50/30/20."""
    if len(matrix)!=3:
        return None,[],False
    complete=all(num(v) is not None for row in matrix for v in row)
    def score(w):
        vals=[weighted(row,w) for row in matrix]
        return weighted(vals,FIXTURE_WEIGHTS)
    return score(STANDARD),[score(w) for w in VARIANTS],complete

def report(token, ids, now=None):
    now=now or datetime.now(timezone.utc)
    table=get_json_with_token(f"{BASE_URL}/competitions/1/table",token)["it"]
    names={str(t["tid"]):t["tn"] for t in table}
    ranks={str(t["tid"]):num(t.get("cpl")) for t in table}
    matches=parse_matches(get_json_with_token(f"{BASE_URL}/competitions/1/matchdays",token))
    def detail(pid):
        try:
            return pid,get_json_with_token(f"{BASE_URL}/competitions/1/players/{pid}",token)
        except Exception:
            return pid,{}
    # Identical requests are already cached by the normal analysis.
    with ThreadPoolExecutor(max_workers=4) as pool:
        players=dict(pool.map(detail,sorted(set(map(str,ids)))))
    schedules={t:next_matches(matches,t,now) for t in names}
    opponents={m["away"] if t==m["home"] else m["home"] for t in names for m in schedules[t]}
    def profile(t):
        try:
            return t,injury_score(get_json_with_token(f"{BASE_URL}/competitions/1/teams/{t}/teamprofile",token))
        except Exception:
            return t,(None,0,0,None)
    with ThreadPoolExecutor(max_workers=4) as pool:
        injuries=dict(pool.map(profile,sorted(opponents)))
    all_upcoming={m["id"]:m for fixtures in schedules.values() for m in fixtures}
    mapping,extra,failures=external_schedule(names,list(all_upcoming.values()))
    print("Workload public schedule sources:", "all returned" if not failures else failures,
          f"; ESPN club mappings {len(mapping)}/{len(names)}",flush=True)
    matchup={}
    for team,fixtures in schedules.items():
        for i,m in enumerate(fixtures):
            opp=m["away"] if team==m["home"] else m["home"]
            rank=ranks.get(opp)
            table_score=100*(rank-1)/(len(names)-1) if rank is not None and 1<=rank<=len(names) and len(names)>1 else None
            inj,known,eligible,share=injuries.get(opp,(None,0,0,None))
            pts,n=form_data(matches,opp,now)
            form=100*(1-pts/(3*n)) if n==5 else None
            load,league_count,extra_count=workload(matches,opp,m["date"],mapping,extra,failures)
            for pos in (1,2,3,4):
                positional,gf,ga=position_score(matches,opp,pos,now)
                values=[table_score,inj,form,load,positional]
                matchup[(team,i,pos)]=dict(fixture=i+1,matchday=m["day"],
                    kickoff=m["date"].isoformat(),opponent=names.get(opp,opp),venue="H" if team==m["home"] else "A",
                    opponent_rank=rank,opponent_form_points=pts,form_games=n,
                    injury_known=known,injury_eligible=eligible,weighted_absence_share=share,
                    prior7d_league=league_count,prior7d_cup_europe=extra_count,
                    opponent_goals_for_pg=gf,opponent_goals_against_pg=ga,
                    **dict(zip(CRITERIA,values)),fixture_score=weighted(values,STANDARD),
                    criterion_weight_coverage=sum(w for v,w in zip(values,STANDARD) if v is not None))
    details=[]; summaries=[]; complete_variants={}
    for pid,p in players.items():
        team=str(p.get("tid",""))
        pos=num(p.get("pos"))
        base=dict(player_id=pid,player=p.get("ln"),team=names.get(team,p.get("tn")),position=pos)
        rows=[matchup[(team,i,pos)] for i in range(3) if (team,i,pos) in matchup]
        details.extend(dict(**base,**r) for r in rows)
        matrix=[[r[k] for k in CRITERIA] for r in rows]
        std,variants,complete=summarize_scores(matrix)
        usable=[s for s in variants if s is not None]
        if complete:
            complete_variants[pid]=variants
        summaries.append(dict(**base,fixtures_found=len(rows),full_criteria=complete,
            average_weight_coverage=weighted([r["criterion_weight_coverage"] for r in rows],FIXTURE_WEIGHTS[:len(rows)]),
            fixture_standard=std,fixture_min=min(usable) if usable else None,
            fixture_mean=sum(usable)/len(usable) if usable else None,
            fixture_max=max(usable) if usable else None,
            fixture_rank_best=None,fixture_rank_worst=None,fixture_top_share_pct=None))
    # Only compare players with all three fixtures and all five criteria.
    if complete_variants:
        ranks_by_pid={pid:[] for pid in complete_variants}
        for i in range(len(VARIANTS)):
            scores={pid:v[i] for pid,v in complete_variants.items()}
            for pid,value in scores.items():
                ranks_by_pid[pid].append(1+sum(s>value+1e-9 for s in scores.values()))
        for row in summaries:
            ranks=ranks_by_pid.get(row["player_id"])
            if ranks:
                row.update(fixture_rank_best=min(ranks),fixture_rank_worst=max(ranks),
                           fixture_top_share_pct=100*ranks.count(1)/len(ranks))
    return pd.DataFrame(details),pd.DataFrame(summaries)


PLAYER_WEIGHTS=(20,20,20,15,15,10)

def player_scores(summary, own, market, opponents, points, starts, predictions, live_values):
    """Combine the approved six criteria; transparent scaling, not learned weights."""
    def keyed(frame):
        if frame is None or frame.empty:
            return {}
        return {str(p["player_id"]):p for p in frame.to_dict("records")}
    own_map,market_map,opp_map=map(keyed,(own,market,opponents))
    points_map,start_map,pred_map=map(keyed,(points,starts,predictions))
    result=[]
    for row in summary.to_dict("records"):
        pid=str(row["player_id"])
        roster=own_map.get(pid) or opp_map.get(pid) or market_map.get(pid) or {}
        pt=points_map.get(pid,{})
        last5=num(pt.get("last5_weighted_avg"))
        season=num(pt.get("season_avg_points"))
        start=num(start_map.get(pid,{}).get("start_11_est_pct"))
        mv=num(live_values.get(pid))
        daily=num(pred_map.get(pid,{}).get("predicted_mv_target"))
        daily_pct=100*daily/mv if daily is not None and mv and mv>0 else None
        # The score uses live MV, never a listing price or stale value.
        # 150 points/game and 10 points/game per EUR million are explicit
        # heuristic benchmarks; 3% daily change maps to 100, -3% to 0.
        ppm=last5/(mv/1e6) if last5 is not None and mv and mv>0 else None
        inputs=[clamp(last5/150*100) if last5 is not None else None,
                clamp(start) if start is not None else None,
                num(row["fixture_standard"]),
                clamp(50+50*daily_pct/3) if daily_pct is not None else None,
                clamp(ppm/10*100) if ppm is not None else None,
                clamp(season/150*100) if season is not None else None]
        coverage=sum(w for v,w in zip(inputs,PLAYER_WEIGHTS) if v is not None)
        complete=coverage==100 and bool(row["full_criteria"])
        def combined(fixture):
            v=inputs.copy()
            v[2]=num(fixture)
            return weighted(v,PLAYER_WEIGHTS)
        result.append(dict(player_id=pid,player=row["player"],team=row["team"],position=row["position"],
            own_squad=pid in own_map,on_market=pid in market_map,
            opponent_manager=opp_map.get(pid,{}).get("manager"),
            availability_status=roster.get("availability_status","Unbekannt"),
            live_mv=mv,last5_appearances_avg=num(pt.get("last5_appearances_avg")),
            last5_matchdays_avg=num(pt.get("last5_matchdays_avg")),last5_weighted_avg=last5,
            season_avg=season,start_60min_pct=start,daily_mv_pct=daily_pct,
            last5_points_per_million=ppm,
            points_score=inputs[0],start_score=inputs[1],fixture_score=inputs[2],
            mv_score=inputs[3],value_score=inputs[4],season_score=inputs[5],
            criterion_weight_coverage=coverage,full_criteria=complete,
            player_standard=combined(row["fixture_standard"]),
            player_min=combined(row["fixture_min"]),player_mean=combined(row["fixture_mean"]),
            player_max=combined(row["fixture_max"])))
    return pd.DataFrame(result)
