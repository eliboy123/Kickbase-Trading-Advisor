"""Progressively enhanced, read-only Advisor UI. No external assets or API calls."""
import html
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote

POS={1:"TW",2:"ABW",3:"MF",4:"ST"}
STATUS={"starter":"Startelfprognose","alternative":"Positionskonkurrenz","not_listed":"Nicht aufgeführt","bench":"Bank","out":"Ausfall","doubtful":"Fraglich","unknown":"Unbekannt"}
TABS=[("overview","Übersicht"),("squad","Mein Kader"),("lineup","Aufstellung"),("market","Transfermarkt"),("opponents","Mitmanager & P2P"),("recent-points","Spielerbewertung"),("accuracy","Modellkontrolle"),("bid-panel","Gebote"),("history","Runs"),("analysis","Analyse")]

def esc(v):
    return html.escape(str(v if v is not None else "–"),quote=True)

def num(v):
    try:
        n=float(v)
        return n if math.isfinite(n) else None
    except (ValueError,TypeError):
        return None

def fmt(v,d=1):
    n=num(v)
    return "–" if n is None else f"{n:,.{d}f}".translate(str.maketrans(",.",".,"))

def money(v):
    n=num(v)
    return "–" if n is None else fmt(n/1e6,2)+" Mio. €"

def signed(v,d=0):
    n=num(v)
    return "–" if n is None else ("+" if n>0 else "")+fmt(n,d)

def tone(v):
    n=num(v)
    return "good" if n is not None and n>0 else "bad" if n is not None and n<0 else ""

def local_date(value):
    try:
        return datetime.fromisoformat(value.replace("Z","+00:00")).astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y · %H:%M")
    except (ValueError,TypeError,AttributeError):
        return "Unbekannt"

def iso_equal(a,b):
    try:
        a,b=[datetime.fromisoformat(x.replace("Z","+00:00")) for x in (a,b)]
        return a.tzinfo is not None and b.tzinfo is not None and a==b
    except (TypeError,ValueError,AttributeError):
        return False

def block(text,title):
    # Some old logs emit a literal backslash-n before the header.
    m=re.search(r"^(?:\\n)?=== "+re.escape(title)+r" ===\s*$",text,re.M)
    if not m:
        return ""
    rest=text[m.end():]
    end=re.search(r"^(?:\\n)?=== .+ ===\s*$",rest,re.M)
    return rest[:end.start()] if end else rest

def completed(text):
    if re.search(r"^REPORT INCOMPLETE",text,re.M):
        return False
    codes=re.findall(r"^Exit-Code:\s*(\d+)\s*$",text,re.M)
    if codes:
        return codes[-1]=="0" and bool(re.search(r"^Exit-Code:\s*0\s*$",text.rstrip().splitlines()[-1]))
    # Shell-exported logs have no Exit-Code trailer; require terminal API summary.
    return bool(re.search(r"^API statistics:.*runtime=.*s\s*$",text.rstrip().splitlines()[-1] if text.strip() else ""))

def parse_opponents(text,captured,day):
    out=[]
    seen=set()
    for line in block(text,"LIGAINSIDER OPPONENT CONTEXT").splitlines():
        if not line.startswith("{"):
            continue
        try:
            r=json.loads(line)
            pid=str(r["player_id"])
            if not pid.isdigit() or not r.get("manager") or not iso_equal(r.get("captured"),captured) or int(r["matchday"])!=int(day):
                continue
            if pid in seen:
                # Reject ambiguous snapshot rather than choosing an owner.
                return []
            seen.add(pid)
            if not all(k in r for k in ("name","expected","fantasy_selection","ligainsider_status","roster_verified","on_market")):
                return []
            out.append(r)
        except (ValueError,TypeError,KeyError):
            return []
    return out

def snapshot_log(root,captured,day):
    files=list((root/"runs").glob("*.txt"))+list((root/"logs").glob("advisor-*.log"))
    candidates=[]
    for p in files:
        try:
            if p.is_file() and p.stat().st_size<=20_000_000:
                candidates.append((p.stat().st_mtime,p))
        except OSError:
            pass
    for _,p in sorted(candidates,key=lambda x:x[0],reverse=True)[:30]:
        try:
            raw=p.read_text(encoding="utf-8",errors="replace")
            if not completed(raw):
                continue
            stamp=re.search(r"^LigaInsider input: ST (\d+),.*asof=(\S+)",raw,re.M)
            if not stamp or int(stamp[1])!=int(day) or not iso_equal(stamp[2],captured):
                continue
            return p,raw
        except (OSError,ValueError):
            continue
    return None,""

def integer_text(s):
    if re.fullmatch(r"[+-]?\d[\d.,]*",s or ""):
        try:
            return int(s.replace(".","").replace(",",""))
        except ValueError:
            pass
    return None

def totals(text):
    def get(pattern,source):
        m=re.search(pattern,source,re.M)
        return integer_text(m[1]) if m else None
    bids=block(text,"MY OPEN BIDS")
    listings=block(text,"MY PLAYERS ON TRANSFER MARKET")
    return dict(bid_count=get(r"^Identified open bids:\s*(\d+)",bids),
        bid_total=get(r"^Total known bid amount:\s*([\d.,]+) EUR",bids),
        listing_count=get(r"^Identified own listings:\s*(\d+)",listings),
        listing_total=get(r"^Total known asking prices \(not guaranteed proceeds\):\s*([\d.,]+) EUR",listings),
        realized=get(r"^Known realized P&L:\s*([+-]?[\d.,]+) EUR",text),
        unrealized=get(r"^Known unrealized P&L:\s*([+-]?[\d.,]+) EUR",text))

def standings(text):
    out=[]
    for line in block(text,"LEAGUE STANDINGS").splitlines():
        m=re.match(r"^\s*(.+?)\s{2,}([\d.]+)\s*$",line)
        if m:
            pts=integer_text(m[2])
            if pts is not None:
                out.append((m[1],pts))
    return out

def budget_rows(text):
    out={}
    for line in block(text,"Manager Budgets").splitlines():
        m=re.match(r"^\s*\d+\s+(.+?)\s+(-?[\d.]+)\s+([\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s*$",line)
        if m:
            out[m[1].strip()]=[integer_text(x) for x in m.groups()[1:]]
    return out

def metric(label,value,sub="",cls=""):
    return '<div class="metric md-metric"><small>'+esc(label)+'</small><strong class="'+esc(cls)+'">'+esc(value)+'</strong><span>'+esc(sub)+'</span></div>'

def panel(id,title,description,content):
    return '<section class="md-panel" id="'+esc(id)+'"><div class="md-section-head"><div><h2>'+esc(title)+'</h2><p class="muted">'+esc(description)+'</p></div></div>'+content+'</section>'

def badge(status,count=None,availability=None):
    if num(availability)==0:
        status="out"
    status=status if status in STATUS else "unknown"
    name=STATUS[status]
    if status=="alternative" and num(count) is not None:
        n=int(count)
        name=str(n)+(" Konkurrent" if n==1 else " Konkurrenten")
    return '<span class="md-status md-'+esc(status)+'"><i></i>'+esc(name)+'</span>'

def cell(value,display=None,cls=""):
    n=num(value)
    sort=str(n) if n is not None else ""
    return '<td data-sort="'+esc(sort)+'" class="'+esc(cls)+'">'+(esc(value) if display is None else display)+'</td>'

def table(headers,rows,ident,filters=False):
    # rows already escaped by cell(). All controls are progressive enhancement.
    head=''.join('<th scope="col"><button type="button" class="md-sort" data-col="'+str(i)+'">'+esc(h)+' <span aria-hidden="true">↕</span></button></th>' for i,h in enumerate(headers))
    return '<div class="md-table-wrap scroll"><table id="'+esc(ident)+'" class="md-table"><thead><tr>'+head+'</tr></thead><tbody>'+''.join(rows)+'</tbody></table></div>' if rows else '<div class="md-empty">Keine Daten in diesem Snapshot.</div>'

def filters(ident,owners=(),opponents=False):
    opt=''.join('<option value="'+esc(o)+'">'+esc(o)+'</option>' for o in sorted(owners,key=str.casefold))
    status=''.join('<option value="'+esc(k)+'">'+esc(v)+'</option>' for k,v in STATUS.items())
    return '<div class="md-filters" data-table="'+esc(ident)+'"><label>Suche<input type="search" data-filter="q" placeholder="Spieler oder Verein"></label><label>Position<select data-filter="position"><option value="">Alle</option>'+''.join('<option value="'+str(k)+'">'+v+'</option>' for k,v in POS.items())+'</select></label><label>LigaInsider<select data-filter="status"><option value="">Alle</option>'+status+'</select></label>'+('<label>Manager<select data-filter="owner"><option value="">Alle</option>'+opt+'</select></label><label>Verfügbarkeit<select data-filter="selection"><option value="">Alle Spieler</option><option value="off">Nicht auf dem Markt</option><option value="bench">Nicht aufgestellt</option><option value="p2p">P2P-Kandidaten</option></select></label>' if opponents else '')+'<label>Max. MW (Mio. €)<input type="number" min="0" step="1" data-filter="price" placeholder="Unbegrenzt"></label><button class="md-secondary" type="button" data-reset>Filter löschen</button><output aria-live="polite" data-count></output></div>'

def player_row(p,group):
    obs=p.get("ligainsider") or {}
    status=p.get("ligainsider_status") or obs.get("status","unknown")
    if status not in STATUS:
        status="unknown"
    if num(p.get("availability"))==0:
        status="out"
    name=p.get("name")
    club=p.get("club") or obs.get("team") or p.get("team_name")
    owner=p.get("manager","")
    slot=p.get("fantasy_selection","unknown") if group=="opponent" else ("selected" if p.get("selected") else "not_selected")
    mv=num(p.get("mv"))
    market=p.get("on_market",group=="market")
    p2p=group=="opponent" and p.get("roster_verified") and not market and status in ("starter","alternative") and p.get("source")!="fallback" and p.get("availability_status")=="Kein Ausfall gemeldet" and num(p.get("availability"))==1 and mv is not None and mv>0 and (num(p.get("expected")) or 0)>0
    attrs={"owner":owner,"position":p.get("position"),"status":status,"selection":slot,"market":"yes" if market else "no","price":mv/1e6 if mv is not None else "","p2p":"yes" if p2p else "no"}
    cells=[cell(name,'<strong>'+esc(name)+'</strong><small class="md-sub">'+esc(club or "Verein unbekannt")+'</small>'),cell(POS.get(p.get("position"),"–"))]
    if group=="opponent":
        cells += [cell(owner),cell(slot,esc({"selected":"Aufgestellt","not_selected":"Nicht aufgestellt","unknown":"Unbekannt"}.get(slot,"Unbekannt")))]
    elif group=="squad":
        cells += [cell(slot,esc("XI" if slot=="selected" else "Bank"))]
    cells += [cell(status,badge(status,p.get("competition_count",obs.get("competition_count")),p.get("availability"))),
        cell(p.get("expected"),'<strong>'+fmt(p.get("expected"),2)+'</strong>'),
        cell(p.get("ligainsider_delta"),esc(signed(p.get("ligainsider_delta"),2)),tone(p.get("ligainsider_delta"))),
        cell(mv,esc(money(mv))),
        cell(p.get("daily_mv_change"),esc(signed(p.get("daily_mv_change"))+(" €" if num(p.get("daily_mv_change")) is not None else "")),tone(p.get("daily_mv_change"))),
        cell(p.get("points_per_million"),esc(fmt(p.get("points_per_million"),2)))]
    if group=="market":
        cells.append(cell(p.get("listing_price"),esc(money(p.get("listing_price")))))
    if group=="opponent":
        cells.append(cell("Ja" if market else "Nein"))
    cells += [cell(p.get("risk"),esc(fmt(p.get("risk")))),cell(p.get("source"),esc({"last5":"Letzte 5","season":"Saison","fallback":"Ersatzwert"}.get(p.get("source"),"Unbekannt")))]
    return '<tr '+ ' '.join('data-'+k+'="'+esc(v)+'"' for k,v in attrs.items())+'>'+''.join(cells)+'</tr>'

def players_panel(ident,title,description,players,group):
    headers=["Spieler","Pos."]+(["Manager","Fantasy-XI"] if group=="opponent" else ["Fantasy-XI"] if group=="squad" else [])+["LigaInsider","Prognose","LI Δ","Marktwert","MW/Tag","Pkt./Mio."]+(["Angebot"] if group=="market" else ["Am Markt"] if group=="opponent" else [])+["Risiko","Basis"]
    ordered=sorted(players,key=lambda p:num(p.get("expected")) if num(p.get("expected")) is not None else -math.inf,reverse=True)
    return panel(ident,title,description,filters(ident+"-table",{str(p["manager"]) for p in players if p.get("manager")},group=="opponent")+table(headers,[player_row(p,group) for p in ordered],ident+"-table"))

def formation(plan,own):
    names=plan.get("players",[])
    chosen=[p for p in own if p.get("name") in names]
    if len(chosen)!=11 or len(set(names))!=11:
        return '<p>'+esc(", ".join(names))+'</p>'
    rows=[]
    for pos in (4,3,2,1):
        ps=[p for p in chosen if p.get("position")==pos]
        rows.append('<div class="md-pitch-line">'+''.join('<div class="md-pitch-player"><span class="md-shirt">'+esc(POS[pos])+'</span><strong>'+esc(p.get("name"))+'</strong><small>'+fmt(p.get("expected"),1)+'</small></div>' for p in ps)+'</div>')
    return '<div class="md-pitch" aria-label="Empfohlene Formation">'+''.join(rows)+'</div>'

def manager_summary(opponents,raw):
    by=defaultdict(list)
    for p in opponents:
        by[p.get("manager")].append(p)
    rank={n:(i+1,pts) for i,(n,pts) in enumerate(standings(raw))}
    budgets=budget_rows(raw)
    result=[]
    for name,g in by.items():
        selected=[p for p in g if p.get("fantasy_selection")=="selected"]
        values=[num(p.get("expected")) for p in selected]
        valid=len(selected)==11 and len({p.get("lineup_slot") for p in selected})==11 and None not in {p.get("lineup_slot") for p in selected} and all(p.get("roster_verified") and p.get("source")!="fallback" for p in g if p in selected) and all(v is not None for v in values)
        # Match exported scorer's own coverage: no incomplete total labelled complete.
        total=sum(v for v in values if v is not None) if valid else None
        place,pts=rank.get(name,(None,None))
        b=budgets.get(name,[None]*4)
        result.append((name,place,pts,len(g),len(selected),sum(p.get("ligainsider_status") not in (None,"unknown") for p in g),total,b[1],b[3]))
    return sorted(result,key=lambda r:r[1] or 999)

def render(root,load_dashboard,render_recent=None):
    root=Path(root)
    try:
        data=load_dashboard(root)
    except Exception:
        data=None
    nav='<nav class="md-nav" aria-label="Dashboard Navigation">'+''.join('<a href="#'+i+'" data-tab="'+i+'">'+esc(n)+'</a>' for i,n in TABS)+'</nav>'
    if not data:
        return nav+panel("overview","Advisor · Übersicht","Keine gespeicherte finale Prognose.","<p>Starte eine normale Analyse. Die vorhandenen Analyse- und Gebotsfunktionen bleiben nutzbar.</p>")+"<script>"+SCRIPT+"</script>"
    d=data["decision"]
    own=[p for p in data["players"] if p.get("group")=="squad"]
    market=[p for p in data["players"] if p.get("group")=="market"]
    path,raw=snapshot_log(root,data["captured"],data["day"])
    opponents=parse_opponents(raw,data["captured"],data["day"]) if raw else []
    t=totals(raw)
    values=[num(p.get("mv")) for p in own]
    growth=[num(p.get("daily_mv_change")) for p in own]
    balance=num(d.get("budget"))
    value=sum(values) if values and all(v is not None for v in values) else None
    daily=sum(v for v in growth if v is not None) if any(v is not None for v in growth) else None
    best=d.get("plans",{}).get("deadline_budget") or {}
    selected=sum(bool(p.get("selected")) for p in own)
    linked=sum(bool(p.get("ligainsider")) for p in own)
    tiles='<div class="metrics md-metrics">'+metric("Aktuelle XI · Prognose",fmt(d.get("expected"))+" Pkt.",str(selected)+"/11 ausgewählt")+metric("Kontostand",money(balance),"Vor weiteren Transfers",tone(balance))+metric("Kaderwert",money(value),str(len(own))+" Spieler")+metric("MW-Prognose",signed(daily)+" €" if daily is not None else "–",str(sum(v is not None for v in growth))+"/"+str(len(own))+" Spieler",tone(daily))+metric("Offene Gebote",money(t["bid_total"]),str(t["bid_count"])+" Gebote" if t["bid_count"] is not None else "Keine verifizierten Run-Daten")+metric("Beste finanzierbare XI",fmt(best.get("points"))+" Pkt.",money(best.get("cash_if_all_bench_sold"))+" Restbudget")+'</div>'
    notice='<div class="md-notice"><strong>'+("Passender abgeschlossener Run" if path else "Gespeicherte Prognose ohne passenden abgeschlossenen Run")+'</strong><span>'+esc(path.name if path else "Zusätzliche Run-Daten werden nicht mit einem anderen Snapshot vermischt.")+'</span></div>'
    action='<div class="md-action-grid"><a href="#lineup" data-tab="lineup"><strong>Aufstellung optimieren</strong><span>Varianten und Deadline-Budget</span></a><a href="#opponents" data-tab="opponents"><strong>P2P-Kandidaten finden</strong><span>'+str(len(opponents))+' Mitmanager-Spieler im Snapshot</span></a><a href="#market" data-tab="market"><strong>Transfermarkt prüfen</strong><span>'+str(len(market))+' Prognosen</span></a><a href="#bid-panel" data-tab="bid-panel"><strong>Gebot vorbereiten</strong><span>Bestehendes Gebotsformular öffnen</span></a></div>'
    finance='<div class="metrics md-metrics">'+metric("Realisierter Trading-P&L",money(t["realized"]),"Bekannte Anschaffungskosten",tone(t["realized"]))+metric("Unrealisierter Trading-P&L",money(t["unrealized"]),"Nur bekannte Kostenbasis",tone(t["unrealized"]))+metric("Eigene Angebote",money(t["listing_total"]),str(t["listing_count"])+" Listings" if t["listing_count"] is not None else "Unbekannt")+metric("LigaInsider · Kader",str(linked)+"/"+str(len(own)),"Verknüpfte Spieler")+'</div>'
    overview=panel("overview","Spieltag "+str(data["day"])+" · Übersicht",local_date(data["captured"])+" · Letzte gespeicherte Prognose · keine Live-Abfrage",notice+tiles+action+'<h3>Trading & Datenqualität</h3>'+finance+'<p class="muted">MW-Prognosen sind keine liquiden Mittel. Gebote können zusätzlich belasten. Fehlende Werte werden nicht als null ausgegeben.</p>')
    own_html=players_panel("squad","Mein Kader","LigaInsider und finale Punkteprognose. LI Δ = Veränderung gegenüber der Prognose ohne LigaInsider.",own,"squad")
    market_html=players_panel("market","Transfermarkt","Angebotspreis und Marktwert sind getrennt. Keine automatische Gebotsabgabe.",market,"market")
    cards=[]
    for key,label in (("deadline_budget","Deadline-Budget"),("max_points","Maximale Punkte"),("balanced","Ausgewogen"),("low_risk","Geringes Risiko")):
        p=d.get("plans",{}).get(key)
        if not p:
            continue
        cash=p.get("cash_if_all_bench_sold")
        cards.append('<details class="md-plan"'+(' open' if key=="deadline_budget" else '')+'><summary><span>'+esc(label)+'</span><strong>'+fmt(p.get("points"),2)+' Pkt.</strong><span class="'+tone(cash)+'">'+esc(money(cash))+'</span></summary>'+formation(p,own)+'<p><strong>Verkaufen:</strong> '+esc(", ".join(p.get("sell",[])) or "Keine")+'</p><p class="muted">Gegnerkonflikte: '+esc(p.get("conflicts"))+' · Risiko: '+fmt(p.get("risk"))+'</p></details>')
    lineup=panel("lineup","Aufstellungsplanung","Restbudget unter Annahme der angegebenen Verkäufe zum aktuellen MW. Offene Gebote und Gebühren nicht einberechnet.",''.join(cards) or '<p>Keine passende Variante gespeichert.</p>')
    rows=[]
    for r in manager_summary(opponents,raw):
        name,place,pts,count,xi,known,expected,mv,buy=r
        rows.append("<tr>"+cell(name)+cell(place,esc(place))+cell(pts,esc(fmt(pts,0)))+cell(count)+cell(xi,esc(str(xi)+"/11"))+cell(known,esc(str(known)+"/"+str(count)))+cell(expected,esc(fmt(expected,2)))+cell(mv,esc(money(mv)))+cell(buy,esc(money(buy)))+"</tr>")
    opp_content='<h3>Manager-Übersicht</h3>'+table(["Manager","Rang","Saisonpunkte","Kader","XI","LI-Abdeckung","XI-Prognose","Kaderwert","Kaufspielraum"],rows,"manager-table")+'<p class="muted">Nur vollständige XI mit verifizierten Kaderdaten und ohne Ersatzwerte erhalten eine Gesamtprognose. Gemeinsame Modellkalibrierung, keine garantierten Ergebnisse.</p>'
    if opponents:
        opp_content+='<div class="md-shortcuts"><button type="button" data-preset="p2p">P2P außerhalb des Markts</button><button type="button" data-preset="bench">Nicht aufgestellt</button><button type="button" data-preset="">Alle Spieler</button></div>'
        opp_content+=filters("opponents-table",{str(p["manager"]) for p in opponents},True)+table(["Spieler","Pos.","Manager","Fantasy-XI","LigaInsider","Prognose","LI Δ","Marktwert","MW/Tag","Pkt./Mio.","Am Markt","Risiko","Basis"],[player_row(p,"opponent") for p in sorted(opponents,key=lambda p:num(p.get("expected")) or 0,reverse=True)],"opponents-table")
    else:
        opp_content+='<div class="md-empty">Keine Mitmanager-Prognosen aus einem passenden abgeschlossenen Run gefunden. Starte eine normale Analyse.</div>'
    opponents_html=panel("opponents","Mitmanager & P2P",str(len(opponents))+" Spieler · Fantasy-Aufstellung und Bundesliga-Startelf sind unterschiedliche Angaben.",opp_content)
    history=[ "<tr>"+cell(day)+cell(b,esc(fmt(b)))+cell(y,esc(fmt(y)))+cell(y-b if y is not None and b is not None else None,esc(signed(y-b,1)) if y is not None and b is not None else "–")+"</tr>" for day,b,y in data.get("history",[])]
    prospective=["<tr>"+cell(day)+cell(b,esc(fmt(b)))+cell(y,esc(fmt(y)))+"</tr>" for day,b,y in data.get("prospective",[])]
    obs=data.get("observed") or (0,None,None)
    work=["<tr>"+cell(p.get("name"))+cell(p.get("own_rest"),esc(fmt(p.get("own_rest"))))+cell(p.get("opponent_rest"),esc(fmt(p.get("opponent_rest"))))+cell("Ja" if p.get("workload_known") else "Unbekannt")+"</tr>" for p in own]
    accuracy=panel("accuracy","Modellkontrolle","Historische Referenzen und tatsächlich archivierte Prognosen. LigaInsider-Faktoren sind experimentell.",'<div class="metrics md-metrics">'+metric("Spieler-Vergleiche",fmt(obs[0],0))+metric("MAE",fmt(obs[1],2))+metric("Bias",fmt(obs[2],2))+metric("Modell",d.get("model","–"))+'</div><h3>Historische Referenz</h3>'+table(["ST","Erwartet","Ist","Abweichung"],history,"hist-table")+'<h3>Verifizierte Prognosen</h3>'+table(["ST","Erwartet","Ist"],prospective,"prospective-table")+'<h3>Wettbewerbsbelastung</h3>'+table(["Spieler","Eigene Pause (h)","Gegnerpause (h)","Daten vorhanden"],work,"work-table"))
    recent=""
    if render_recent:
        try:
            recent=render_recent(root)
        except Exception:
            recent=panel("recent-points","Spielerbewertung","Historischer Score","<p>Ansicht momentan nicht verfügbar.</p>")
    return nav+overview+own_html+lineup+market_html+opponents_html+recent+accuracy+"<script>"+SCRIPT+"</script>"

def render_logs(runs):
    candidates=[]
    for p in Path(runs).glob("*.txt"):
        try:
            candidates.append((p.stat().st_mtime,p))
        except OSError:
            pass
    rows=[]
    for stamp,p in sorted(candidates,key=lambda x:x[0],reverse=True):
        try:
            with p.open("rb") as f:
                f.seek(max(0,p.stat().st_size-8192))
                tail=f.read().decode(errors="replace")
            codes=re.findall(r"^Exit-Code:\s*(\d+)\s*$",tail,re.M)
            state="Erfolgreich" if codes and codes[-1]=="0" else "Fehler" if codes else "Unvollständig / läuft"
            cls="starter" if state=="Erfolgreich" else "out" if state=="Fehler" else "unknown"
            rows.append('<div class="runrow"><div><strong>'+esc(p.stem)+'</strong><small class="md-sub">'+esc(datetime.fromtimestamp(stamp,ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y · %H:%M"))+'</small></div><span class="md-status md-'+cls+'">'+esc(state)+'</span><a class="loglink" href="/log?name='+quote(p.name,safe="")+'">Protokoll</a></div>')
        except OSError:
            pass
    return ''.join(rows) or "Noch keine gespeicherten Runs."
