"""Read-only dashboard for the existing TrueNAS Advisor WebUI."""
import html
import json
import math
import os
import sqlite3
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

def esc(v):
    return html.escape(str(v),quote=True)

def fmt(v,d=1):
    try:
        n=float(v)
        if not math.isfinite(n): return "–"
        return f"{n:,.{d}f}".translate(str.maketrans(",.",".,"))
    except (ValueError,TypeError):
        return "–"

def money(v):
    return fmt(float(v)/1e6,2)+" Mio. €" if isinstance(v,(int,float)) else "–"

def change(v):
    if not isinstance(v,(int,float)): return "–"
    return f'<span class="{"good" if v>=0 else "bad"}">{esc(("+" if v>0 else "")+fmt(v,0))} €</span>'

def local_date(value):
    try:
        return datetime.fromisoformat(value.replace("Z","+00:00")).astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")
    except (ValueError,TypeError):
        return str(value)

def table(headers,rows):
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+str(c)+'</td>' for c in r)+'</tr>' for r in rows)+'</tbody></table></div>'

def metric(label,value,cls=""):
    return '<div class="metric"><small>'+esc(label)+'</small><strong class="'+esc(cls)+'">'+esc(value)+'</strong></div>'

def section(title,body,ident=""):
    return '<section id="'+esc(ident)+'"><h2>'+esc(title)+'</h2>'+body+'</section>'

def load_dashboard(root):
    db=Path(os.environ.get("KICKBASE_MATCHDAY_DB","matchday_history.db"))
    if not db.is_absolute(): db=root/db
    if not db.is_file(): return None
    with sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=3) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        row=c.execute("SELECT league,season,manager,day,captured,payload FROM final_decisions ORDER BY captured DESC LIMIT 1").fetchone()
        if not row: return None
        league,season,manager,day,captured,raw=row
        key=(league,season,manager)
        players=[json.loads(r[0]) for r in c.execute("SELECT payload FROM final_player_forecasts WHERE league=? AND season=? AND manager=? AND day=? AND captured=?",(*key,day,captured))]
        details=[json.loads(r[0]) for r in c.execute("SELECT context_json FROM individual_point_forecasts WHERE league=? AND season=? AND manager=? AND day=? AND captured=?",(*key,day,captured))]
        history=c.execute("""SELECT h.day,h.baseline,p.points FROM historical_squads h
            LEFT JOIN matchday_points p ON p.league=h.league AND p.season=h.season AND p.manager=h.manager AND p.day=h.day
            WHERE h.league=? AND h.season=? AND h.manager=? ORDER BY h.day""",key).fetchall()
        observed=c.execute("SELECT COUNT(*),AVG(ABS(error)),AVG(error) FROM final_forecast_results WHERE league=? AND season=? AND manager=?",key).fetchone()
        prospective=c.execute("""SELECT f.day,f.expected,p.points FROM point_forecasts f
            JOIN verified_snapshot_results v ON v.league=f.league AND v.season=f.season AND v.manager=f.manager AND v.day=f.day AND v.captured=f.captured AND v.status='verified'
            JOIN matchday_points p ON p.league=f.league AND p.season=f.season AND p.manager=f.manager AND p.day=f.day
            WHERE f.league=? AND f.season=? AND f.manager=? AND f.selected=1 ORDER BY f.day""",key).fetchall()
        return dict(decision=json.loads(raw),day=day,captured=captured,players=players,details=details,history=history,observed=observed,prospective=prospective)

CSS="""
nav{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 20px}nav a,.loglink{color:#8fc3ff;text-decoration:none;padding:7px 10px;border:1px solid #3b5064;border-radius:8px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px;margin-bottom:12px}.metric{background:#15212c;padding:14px;border:1px solid #344655;border-radius:10px}.metric strong{display:block;font-size:23px;margin-top:8px}.good{color:#8ce4b5}.bad{color:#ffabab}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}th,td{text-align:right;padding:10px 8px;border-bottom:1px solid #344655}th{color:#aab8c5;font-size:12px}th:first-child,td:first-child{text-align:left}tr:hover{background:#243647}.plan-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px}.plan{border:1px solid #344655;border-radius:10px;padding:12px}.plan h3{margin:0 0 10px;font-size:16px}.plan strong{font-size:22px}.muted{color:#aab8c5;font-size:13px}.runrow{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:9px 0;border-bottom:1px solid #344655}h2{font-size:20px;margin-top:0}section{scroll-margin-top:12px}a{color:#8fc3ff}.metric small{font-size:12px}.pill{border:1px solid #536171;border-radius:12px;padding:2px 6px;font-size:11px;color:#aab8c5}
"""

def render(root):
    try:
        data=load_dashboard(root)
    except (sqlite3.Error,ValueError,OSError,KeyError,TypeError):
        return section("Dashboard","<p>Die Dashboard-Daten sind noch nicht verfügbar. Starte eine normale Analyse. Das Run-Protokoll bleibt verfügbar.</p>","dashboard")
    if not data:
        return section("Dashboard","<p>Noch keine abgeschlossene finale Prognose gespeichert. Starte eine normale Analyse.</p>","dashboard")
    d=data["decision"]
    budget=d.get("budget")
    band=d.get("band")
    observed=data["observed"]
    own=sorted([p for p in data["players"] if p.get("group")=="squad"],key=lambda p:p.get("expected",0),reverse=True)
    market=sorted([p for p in data["players"] if p.get("group")=="market"],key=lambda p:p.get("expected",0),reverse=True)
    detail={p.get("player_id"):p for p in data["details"]}
    known=sum(bool(p.get("workload_known")) for p in own)
    selected=sum(bool(p.get("selected")) for p in own)
    nav='<nav>'+''.join(f'<a href="#{i}">{esc(n)}</a>' for i,n in (("analysis","Analyse"),("squad","Kader"),("lineup","Startelf"),("market","Transfermarkt"),("workload","Belastung"),("accuracy","Prognosekontrolle"),("history","Runs")) )+'</nav>'
    metrics='<div class="metrics">'+metric("Spieltag",data["day"])+metric("Erwartete Punkte",fmt(d.get("expected")))+metric("Kontostand",money(budget),"bad" if isinstance(budget,(float,int)) and budget<0 else "")+metric("ESPN-Kaderabdeckung",f"{known}/{len(own)}")+'</div>'
    summary=metrics+'<p class="muted">Datenstand: '+esc(local_date(data["captured"]))+' · Aufgestellt: '+str(selected)+'/11 · Modell: '+esc(d.get("model","–"))+' · Referenz: '+fmt(d.get("reference"))+' Punkte. Die Anzeige zeigt den letzten gespeicherten Stand, keine Live-Kontostandsabfrage.</p>'
    if isinstance(band,list) and len(band)==2:
        summary+='<p class="muted">Orientierender Fehlerbereich: '+fmt(band[0])+' bis '+fmt(band[1])+' Punkte; kein abgesichertes Prognoseintervall.</p>'
    pos={1:"TW",2:"ABW",3:"MF",4:"ST"}
    rows=[[esc(p.get("name"))+(' <span class="pill">XI</span>' if p.get("selected") else ""),esc(pos.get(p.get("position"),"?")),fmt(p.get("raw")),fmt(p.get("expected")),money(p.get("mv")),fmt(p.get("points_per_million"),2),fmt(p.get("risk")),fmt(p.get("availability"),2)] for p in own]
    squad=section("Mein Kader",table(["Spieler","Pos.","Last 5","Prognose","Marktwert","Pkt./Mio.","Risiko","Verfügbarkeit*"],rows)+'<p class="muted">* Modellfaktor, keine offizielle Einsatzwahrscheinlichkeit. Risiko: Modellkennzahl, kleiner ist günstiger.</p>',"squad")
    plans=[]
    for k,label in (("max_points","Maximale Punkte"),("balanced","Ausgewogen"),("low_risk","Geringes Risiko"),("deadline_budget","Deadline-Budget")):
        p=d.get("plans",{}).get(k)
        if not p:
            plans.append('<div class="plan"><h3>'+esc(label)+'</h3><p>Keine passende Variante.</p></div>')
            continue
        cash=p.get("cash_if_all_bench_sold")
        plans.append('<div class="plan"><h3>'+esc(label)+'</h3><strong>'+fmt(p.get("points"))+' Pkt.</strong><p>'+esc(", ".join(p.get("players",[])))+'</p><p class="muted">Gegnerkonflikte: '+esc(p.get("conflicts"))+'<br>Verkaufsszenario: '+esc(", ".join(p.get("sell",[])) or "keine")+'</p><p class="'+("bad" if isinstance(cash,(int,float)) and cash<0 else "good")+'">'+esc(money(cash))+'</p></div>')
    lineup=section("Startelf-Empfehlungen",'<div class="plan-grid">'+''.join(plans)+'</div><p class="muted">Kontostand unter der Annahme eines Verkaufs aller genannten Bankspieler zum Marktwert. Offene Gebote und zukünftige Marktwertänderungen nicht eingerechnet. Keine automatische Aufstellung oder Verkäufe.</p>',"lineup")
    market_rows=[[esc(p.get("name")),esc(pos.get(p.get("position"),"?")),fmt(p.get("expected")),money(p.get("listing_price")),money(p.get("mv")),change(p.get("daily_mv_change")),fmt(p.get("points_per_asking_million"),2),fmt(p.get("risk"))] for p in market]
    market_html=section("Transfermarkt",table(["Spieler","Pos.","Prognose","Angebot","Marktwert","MW/Tag","Pkt./Mio. Angebot","Risiko"],market_rows) if market_rows else "<p>Keine gespeicherten Marktangebote.</p>","market")
    work=[]
    for p in own:
        w=detail.get(p.get("player_id"),{})
        ow=w.get("own_workload",{})
        op=w.get("opponent_workload",{})
        work.append([esc(p.get("name")),fmt(p.get("own_rest")),fmt(p.get("opponent_rest")),fmt(ow.get("played_7d"),0),fmt(ow.get("scheduled_7d"),0),fmt(ow.get("extra_7d"),0),"Ja" if p.get("workload_known") else "Unbekannt"])
    workload=section("Wettbewerbsbelastung",table(["Spieler","Eigene Pause (h)","Gegner (h)","Gespielt / 7d","Geplant / 7d","Pokal/Europa","Daten vorhanden"],work)+'<p class="muted">Pause zwischen Anpfiffen; – bedeutet kein genauer Wert. Bei Bankspielern liegen möglicherweise nur die im finalen Modell gespeicherten Pausenzeiten vor.</p>',"workload")
    hist=[[esc(day),fmt(b),fmt(y,0),fmt(y-b) if b is not None and y is not None else "–"] for day,b,y in data["history"]]
    pro=[[esc(day),fmt(b),fmt(y,0),fmt(y-b)] for day,b,y in data["prospective"]]
    accuracy=section("Prognosekontrolle",'<div class="metrics">'+metric("Echte Spieler-Vergleiche",observed[0])+metric("Spieler-MAE",fmt(observed[1],2))+metric("Spieler-Bias",fmt(observed[2],2))+'</div><h3>Historische Referenz</h3>'+table(["ST","Erwartet","Ist","Abweichung"],hist)+'<h3>Archivierte kalibrierte Prognosen</h3>'+(table(["ST","Erwartet","Ist","Abweichung"],pro) if pro else '<p class="muted">Noch kein abgeschlossener verifizierter Prognosespieltag.</p>'),"accuracy")
    return nav+section("Dashboard",summary,"dashboard")+squad+lineup+market_html+workload+accuracy

def render_logs(runs):
    files=sorted(runs.glob("*.txt"),key=lambda p:p.stat().st_mtime,reverse=True)
    rows=[]
    for f in files:
        try:
            with f.open("rb") as h:
                h.seek(max(0,f.stat().st_size-8192))
                tail=h.read().decode(errors="replace")
            import re
            match=re.findall(r"^Exit-Code:\s*(\d+)\s*$",tail,re.M)
            state="Erfolgreich" if match and match[-1]=="0" else "Fehler" if match else "Läuft / unvollständig"
            rows.append('<div class="runrow"><span>'+esc(f.stem)+' <span class="pill">'+esc(state)+'</span></span><a class="loglink" href="/log?name='+quote(f.name,safe="")+'">Protokoll</a></div>')
        except OSError:
            continue
    return ''.join(rows) or "Noch keine gespeicherten Runs."
