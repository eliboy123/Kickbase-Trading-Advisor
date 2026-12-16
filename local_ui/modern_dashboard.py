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
TABS=[("overview","Übersicht"),("squad","Mein Kader"),("lineup","Aufstellung"),("market","Transfermarkt"),("opponents","Mitmanager & P2P"),("recent-points","Spielerbewertung"),("accuracy","Modellkontrolle"),("bid-panel","Gebote"),("history","Runs"),("analysis","Analyse"),("chatgpt-panel","ChatGPT")]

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

def bid_rows(text,players):
    by_id={str(p.get("player_id")):p for p in players}
    out=[]
    for line in block(text,"MY OPEN BIDS").splitlines():
        m=re.match(r"^\s*\d+\s+(\d+)\s+.*?\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+(\S+)\s+(\S+)\s*$",line)
        if not m:
            continue
        pid,mv,ask,bid,expiry,trend=m.groups()
        p=by_id.get(pid,{})
        out.append((pid,p.get("name") or "ID "+pid,integer_text(mv),integer_text(ask),integer_text(bid),num(expiry)))
    t=totals(text)
    if t["bid_count"]!=len(out) or any(row[4] is None for row in out) or sum(row[4] for row in out)!=t["bid_total"]:
        return []
    return out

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
    cells=[cell(name,'<strong>'+esc(name)+'</strong><small class="md-sub">'+esc(club or "Verein unbekannt")+'</small>'+('<a class="md-bid-link" href="#bid-panel" data-player="'+esc(p.get("player_id"))+'" data-name="'+esc(name)+'">Gebot vorbereiten</a>' if group!="squad" and str(p.get("player_id","")).isdigit() else "")),cell(POS.get(p.get("position"),"–"))]
    if group=="opponent":
        cells += [cell(owner),cell(slot,esc({"selected":"Aufgestellt","not_selected":"Nicht aufgestellt","unknown":"Unbekannt"}.get(slot,"Unbekannt")))]
    elif group=="squad":
        cells += [cell(slot,esc("XI" if slot=="selected" else "Bank"))]
    cells += [cell(status,badge(status,p.get("competition_count",obs.get("competition_count")),p.get("availability"))),
        cell(p.get("expected"),'<strong>'+fmt(p.get("expected"),2)+'</strong>'),
        cell(p.get("robust_avg"),esc(fmt(p.get("robust_avg"),2))+'<small class="md-sub">'+esc(str(p.get("robust_n"))+" Spiele" if num(p.get("robust_avg")) is not None else "Keine belastbare Stichprobe")+'</small>'),
        cell(p.get("robust_expected"),esc(fmt(p.get("robust_expected"),2))),
        cell(p.get("baseline_expected"),esc(fmt(p.get("baseline_expected"),2))),
        cell(p.get("ligainsider_delta"),esc(signed(p.get("ligainsider_delta"),2)),tone(p.get("ligainsider_delta"))),
        cell(mv,esc(money(mv))),
        cell(p.get("daily_mv_change"),esc(signed(p.get("daily_mv_change"))+(" €" if num(p.get("daily_mv_change")) is not None else "")),tone(p.get("daily_mv_change"))),
        cell(p.get("points_per_million"),esc(fmt(p.get("points_per_million"),2)))]
    if group=="market":
        cells.append(cell(p.get("listing_price"),esc(money(p.get("listing_price")))))
        cells.append(cell(p.get("points_per_asking_million"),esc(fmt(p.get("points_per_asking_million"),2))))
    if group=="opponent":
        cells.append(cell("Ja" if market else "Nein"))
    cells += [cell(p.get("risk"),esc(fmt(p.get("risk")))),cell(p.get("source"),esc({"last5":"Letzte 5","season":"Saison","fallback":"Ersatzwert"}.get(p.get("source"),"Unbekannt")))]
    return '<tr '+ ' '.join('data-'+k+'="'+esc(v)+'"' for k,v in attrs.items())+'>'+''.join(cells)+'</tr>'

def players_panel(ident,title,description,players,group):
    headers=["Spieler","Pos."]+(["Manager","Fantasy-XI"] if group=="opponent" else ["Fantasy-XI"] if group=="squad" else [])+["LigaInsider","Prognose","Robuster Ø","Robuste Prognose","Ohne LI","LI Δ","Marktwert","MW/Tag","Pkt./Mio."]+(["Angebot","Pkt./Mio. Angebot"] if group=="market" else ["Am Markt"] if group=="opponent" else [])+["Risiko","Basis"]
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


def transfer_planner(own,market,balance,bids,bid_count,bid_total):
    fields=("player_id","name","position","mv","listing_price","expected","raw","robust_avg","robust_expected","selected")
    players=[]
    seen=set()
    for group,rows in (("own",own),("market",market)):
        for p in rows:
            pid=str(p.get("player_id",""))
            if not pid.isdigit() or pid in seen:
                continue
            seen.add(pid)
            players.append(dict({k:p.get(k) for k in fields},player_id=pid,group=group))
    payload=json.dumps(dict(players=players,balance=balance,bids=[dict(id=x[0],amount=x[4]) for x in bids],bid_count=bid_count,bid_total=bid_total),ensure_ascii=True,allow_nan=False)
    return '<div id="md-transfer-planner" data-plan="'+esc(payload)+'"></div>'

def manager_summary(opponents,raw):
    by=defaultdict(list)
    for p in opponents:
        by[p.get("manager")].append(p)
    rank={n:(i+1,pts) for i,(n,pts) in enumerate(standings(raw))}
    budgets=budget_rows(raw)
    result=[]
    coverage=re.search(r"LigaInsider opponents: \d+/(\d+) linked; (\d+)/(\d+) scored; (\d+)/(\d+) rosters verified; rejected=(\d+)",raw)
    complete_run=bool(coverage and coverage[2]==coverage[3] and coverage[4]==coverage[5] and coverage[6]=="0" and int(coverage[2])==len(opponents))
    for name,g in by.items():
        selected=[p for p in g if p.get("fantasy_selection")=="selected"]
        values=[num(p.get("expected")) for p in selected]
        valid=complete_run and len(selected)==11 and len({p.get("lineup_slot") for p in selected})==11 and None not in {p.get("lineup_slot") for p in selected} and all(p.get("roster_verified") and p.get("source")!="fallback" for p in g if p in selected) and all(v is not None for v in values)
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
    bids=bid_rows(raw,own+market+opponents)
    bid_content=""
    if bids:
        bid_content='<h3>Offene Gebote</h3>'+table(["Spieler","Marktwert","Angebot","Dein Gebot","Restlaufzeit (h)"],["<tr>"+cell(n)+cell(mv,esc(money(mv)))+cell(ask,esc(money(ask)))+cell(bid,esc(money(bid)))+cell(exp,esc(fmt(exp)))+"</tr>" for pid,n,mv,ask,bid,exp in bids],"bids-table")
        if balance is not None and t["bid_total"] is not None:
            bid_content+='<p class="muted">Rechnerischer Kontostand bei Annahme aller bekannten Gebote, vor Verkäufen: '+esc(money(balance-t["bid_total"]))+'. Kein bestätigter Kontostand.</p>'
    elif t["bid_count"] is not None and t["bid_count"]>0:
        bid_content='<p class="muted">Gebotssumme verfügbar; Einzelgebote nicht vollständig lesbar. Bitte Run prüfen.</p>'
    overview=panel("overview","Spieltag "+str(data["day"])+" · Übersicht",local_date(data["captured"])+" · Letzte gespeicherte Prognose · keine Live-Abfrage",notice+tiles+action+bid_content+'<h3>Trading & Datenqualität</h3>'+finance+'<p class="muted">MW-Prognosen sind keine liquiden Mittel. Gebote können zusätzlich belasten. Fehlende Werte werden nicht als null ausgegeben.</p>')
    own_html=players_panel("squad","Mein Kader","LigaInsider und finale Punkteprognose. LI Δ = Veränderung gegenüber der Prognose ohne LigaInsider. Robuster Ø: bis zu fünf bereinigte Spiele; robuste Prognose experimentell.",own,"squad")
    market_html=players_panel("market","Transfermarkt","Angebotspreis und Marktwert sind getrennt. Keine automatische Gebotsabgabe.",market,"market")
    cards=[]
    for key,label in (("deadline_budget","Deadline-Budget"),("max_points","Maximale Punkte"),("balanced","Ausgewogen"),("low_risk","Geringes Risiko")):
        p=d.get("plans",{}).get(key)
        if not p:
            continue
        cash=p.get("cash_if_all_bench_sold")
        cards.append('<details class="md-plan"'+(' open' if key=="deadline_budget" else '')+'><summary><span>'+esc(label)+'</span><strong>'+fmt(p.get("points"),2)+' Pkt.</strong><span class="'+tone(cash)+'">'+esc(money(cash))+'</span></summary>'+formation(p,own)+'<p><strong>Verkaufen:</strong> '+esc(", ".join(p.get("sell",[])) or "Keine")+'</p><p class="muted">Gegnerkonflikte: '+esc(p.get("conflicts"))+' · Risiko: '+fmt(p.get("risk"))+'</p></details>')
    lineup=panel("lineup","Aufstellungsplanung","Interaktive Simulation auf Basis des letzten Runs. Kauf- und Verkaufspreise sowie offene Gebote sind einstellbar.",transfer_planner(own,market,balance,bids,t['bid_count'],t['bid_total'])+(''.join(cards) or '<p>Keine passende Variante gespeichert.</p>'))
    rows=[]
    for r in manager_summary(opponents,raw):
        name,place,pts,count,xi,known,expected,mv,buy=r
        rows.append("<tr>"+cell(name)+cell(place,esc(place))+cell(pts,esc(fmt(pts,0)))+cell(count)+cell(xi,esc(str(xi)+"/11"))+cell(known,esc(str(known)+"/"+str(count)))+cell(expected,esc(fmt(expected,2)))+cell(mv,esc(money(mv)))+cell(buy,esc(money(buy)))+"</tr>")
    opp_content='<h3>Manager-Übersicht</h3>'+table(["Manager","Rang","Saisonpunkte","Kader","XI","LI-Abdeckung","XI-Prognose","Kaderwert","Kaufspielraum"],rows,"manager-table")+'<p class="muted">Nur vollständige XI mit verifizierten Kaderdaten und ohne Ersatzwerte erhalten eine Gesamtprognose. Gemeinsame Modellkalibrierung, keine garantierten Ergebnisse.</p>'
    if opponents:
        opp_content+='<div class="md-shortcuts"><button type="button" data-preset="p2p">P2P außerhalb des Markts</button><button type="button" data-preset="bench">Nicht aufgestellt</button><button type="button" data-preset="">Alle Spieler</button></div>'
        opp_content+=filters("opponents-table",{str(p["manager"]) for p in opponents},True)+table(["Spieler","Pos.","Manager","Fantasy-XI","LigaInsider","Prognose","Robuster Ø","Robuste Prognose","Ohne LI","LI Δ","Marktwert","MW/Tag","Pkt./Mio.","Am Markt","Risiko","Basis"],[player_row(p,"opponent") for p in sorted(opponents,key=lambda p:num(p.get("expected")) or 0,reverse=True)],"opponents-table")
    else:
        opp_content+='<div class="md-empty">Keine Mitmanager-Prognosen aus einem passenden abgeschlossenen Run gefunden. Starte eine normale Analyse.</div>'
    opponents_html=panel("opponents","Mitmanager & P2P",str(len(opponents))+" Spieler · Fantasy-Aufstellung und Bundesliga-Startelf sind unterschiedliche Angaben.",opp_content)
    history=[ "<tr>"+cell(day)+cell(b,esc(fmt(b)))+cell(y,esc(fmt(y)))+cell(y-b if y is not None and b is not None else None,esc(signed(y-b,1)) if y is not None and b is not None else "–")+"</tr>" for day,b,y in data.get("history",[])]
    prospective=["<tr>"+cell(day)+cell(b,esc(fmt(b)))+cell(y,esc(fmt(y)))+"</tr>" for day,b,y in data.get("prospective",[])]
    obs=data.get("observed") or (0,None,None)
    work=[]
    details={p.get("player_id"):p for p in data.get("details",[])}
    for p in own:
        w=details.get(p.get("player_id"),{}).get("own_workload") or {}
        work.append("<tr>"+cell(p.get("name"))+cell(p.get("own_rest"),esc(fmt(p.get("own_rest"))))+cell(p.get("opponent_rest"),esc(fmt(p.get("opponent_rest"))))+cell(w.get("played_7d"),esc(fmt(w.get("played_7d"),0)))+cell(w.get("scheduled_7d"),esc(fmt(w.get("scheduled_7d"),0)))+cell(w.get("extra_7d"),esc(fmt(w.get("extra_7d"),0)))+cell("Ja" if p.get("workload_known") else "Unbekannt")+"</tr>")
    band=d.get("band")
    band_note='<p class="muted">Orientierender historischer Fehlerbereich: '+fmt(band[0])+' bis '+fmt(band[1])+' Punkte; kein abgesichertes Prognoseintervall.</p>' if isinstance(band,list) and len(band)==2 else ""
    accuracy=panel("accuracy","Modellkontrolle","Historische Referenzen und tatsächlich archivierte Prognosen. LigaInsider-Faktoren sind experimentell.",'<div class="metrics md-metrics">'+metric("Spieler-Vergleiche",fmt(obs[0],0))+metric("MAE",fmt(obs[1],2))+metric("Bias",fmt(obs[2],2))+metric("Modell",d.get("model","–"))+'</div>'+band_note+'<h3>Historische Referenz</h3>'+table(["ST","Erwartet","Ist","Abweichung"],history,"hist-table")+'<h3>Verifizierte Prognosen</h3>'+table(["ST","Erwartet","Ist"],prospective,"prospective-table")+'<h3>Wettbewerbsbelastung</h3>'+table(["Spieler","Eigene Pause (h)","Gegnerpause (h)","Gespielt / 7d","Geplant / 7d","Pokal/Europa","Daten vorhanden"],work,"work-table"))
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

CSS="""

.tp-board{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.05fr) minmax(0,1fr);gap:12px;align-items:start}.tp-side{display:grid;gap:12px;min-width:0}.tp-panel{min-width:0;background:#111b28;border:1px solid #344358;border-radius:14px;padding:12px}.tp-panel h3{margin:0 0 4px;font-size:15px}.tp-panel>p{margin:0 0 12px;font-size:12px}.tp-table-wrap{overflow:auto;max-height:430px}.tp-table{width:100%;border-collapse:collapse;font-size:11px;font-variant-numeric:tabular-nums;white-space:nowrap}.tp-table th{color:#a2b1c3;text-align:right;font-size:10px;position:sticky;top:0;background:#172333;padding:7px;z-index:1}.tp-table td{padding:7px 5px;text-align:right;border-bottom:1px solid #2b394b}.tp-table td:first-child,.tp-table th:first-child{text-align:left;position:sticky;left:0;background:#172333;min-width:95px;z-index:1}.tp-table th:first-child{z-index:2}.tp-table td small{display:block;font-size:10px}.tp-table input{width:104px;font-size:11px!important;padding:5px!important}.tp-table tr[draggable]{cursor:grab}.tp-table tr:hover td{background:#263b50}.tp-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:9px;margin:12px 0}.tp-metric{border:1px solid #344358;background:#192637;padding:12px;border-radius:10px;min-width:0}.tp-metric small{display:block;color:#a2b1c3;font-size:11px}.tp-metric strong{display:block;font-size:clamp(15px,1.6vw,23px);font-variant-numeric:tabular-nums;margin:4px 0;overflow-wrap:anywhere}.tp-settings{margin:12px 0;padding:10px 12px;border:1px solid #344358;border-radius:10px}.tp-settings summary{cursor:pointer;color:#a2b1c3}.tp-pitch{min-height:350px!important;padding:10px 4px!important;display:flex;flex-direction:column;justify-content:space-around;overflow:hidden}.tp-line{gap:4px!important;position:relative;padding:15px 0 4px;min-height:74px}.tp-position{position:absolute;top:0;left:4px;font-size:9px;color:#c3dfcf}.tp-player{background:#153d30;border:1px solid #759e8a;border-radius:7px;padding:6px 3px;text-align:center;flex:1;min-width:0;max-width:100px;cursor:grab;color:white;overflow-wrap:anywhere;font-size:11px}.tp-player small{display:block;color:#c1d9cb;font-size:8px}.tp-player strong{display:block;margin:3px 0}.tp-player span{color:#d5f4e3;font-weight:650}.tp-locked{border:2px solid #a6e5c1}.tp-new{background:#346650}.tp-dragging .tp-pitch,.tp-dragging .tp-side{outline:2px dashed #7eaccc;outline-offset:3px}.tp-dialog{width:min(440px,92vw);color:#ebf1f8;background:#182536;border:1px solid #49627c;border-radius:14px;padding:22px}.tp-dialog::backdrop{background:#050a12b8}.tp-dialog input{width:100%;margin-top:5px}.tp-dialog-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:16px;flex-wrap:wrap}.tp-info{font-size:12px;line-height:1.55}.tp-panel>input{width:100%;margin-bottom:10px}.tp-center{position:sticky;top:65px}@media(max-width:1250px){.tp-board{grid-template-columns:1fr 1fr}.tp-center{grid-column:1/-1;grid-row:1;position:static}.tp-pitch{max-width:700px}}@media(max-width:650px){.tp-board{grid-template-columns:1fr}.tp-center{grid-column:1}.tp-player{font-size:10px}.tp-table-wrap{max-height:360px}}

.md-tp-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:9px;border-bottom:1px solid var(--md-border)}.md-tp-row>span,.md-tp-row>strong{flex:1;min-width:120px}.md-tp-row input{width:145px}.md-tp-list{max-height:420px;overflow:auto}.md-tp-list [draggable=true]{cursor:grab}#md-transfer-planner .md-pitch{min-height:110px}#md-transfer-planner label{font-size:12px;color:var(--md-muted)}

:root{color-scheme:dark;--md-bg:#0d121b;--md-surface:#151d29;--md-raised:#1b2635;--md-border:#2b394b;--md-text:#ebf1f8;--md-muted:#a2b1c3;--md-blue:#8bbcff;--md-green:#81d9ae;--md-red:#ff9b9f;--md-amber:#f6cb83}
body:has(.md-nav),body.md-active{background:var(--md-bg)!important;color:var(--md-text)!important;font-family:Inter,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif!important;font-size:14px;line-height:1.55;max-width:1600px!important;margin:0 auto!important;padding:clamp(12px,2.4vw,36px)!important;box-sizing:border-box}
body:has(.md-nav) *,body.md-active *{box-sizing:border-box}
body:has(.md-nav) h1,body.md-active h1{font-size:clamp(24px,3vw,34px);line-height:1.2;letter-spacing:-.04em;margin:8px 0 16px}
body:has(.md-nav) section,body.md-active section{background:var(--md-surface);border:1px solid var(--md-border);border-radius:16px;padding:clamp(15px,2vw,24px);margin:14px 0;box-shadow:0 10px 24px #0002}
.md-nav{display:flex;position:sticky;top:0;z-index:10;align-items:center;gap:6px;overflow-x:auto;flex-wrap:nowrap;padding:10px 4px;margin:0 0 18px;background:var(--md-bg);scrollbar-width:thin}
.md-nav a{border:1px solid transparent;border-radius:8px;padding:9px 13px;color:var(--md-muted);font-size:13px;font-weight:650;white-space:nowrap;line-height:1.2}
.md-nav a[aria-current="page"]{background:#263b57;color:#e5efff;border-color:#41628a}
.md-nav a:hover,.md-action-grid a:hover{color:#fff;border-color:#5c7da1}
.md-panel{scroll-margin-top:85px}
.md-section-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:18px}
.md-section-head h2{font-size:clamp(21px,2.5vw,27px);letter-spacing:-.025em;margin:0}
.md-section-head p{margin:5px 0 0}
.md-panel h3{font-size:16px;margin:24px 0 12px}
.md-metrics{grid-template-columns:repeat(auto-fit,minmax(205px,1fr));gap:12px}
.md-metric{background:var(--md-raised);border-color:var(--md-border);border-radius:12px;padding:16px;min-width:0}
.md-metric strong{font-size:clamp(20px,2.6vw,28px);line-height:1.25;font-variant-numeric:tabular-nums;letter-spacing:-.04em;margin:9px 0 6px}
.md-metric span,.md-metric small,.md-sub{display:block;color:var(--md-muted);font-size:12px;font-weight:500;line-height:1.4}
.md-notice{display:flex;flex-wrap:wrap;justify-content:space-between;gap:6px;padding:12px 14px;margin-bottom:16px;background:#1a293a;border:1px solid #354a63;border-radius:10px;font-size:13px}
.md-notice span{color:var(--md-muted)}
.md-action-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-top:18px}
.md-action-grid a{display:flex;flex-direction:column;gap:6px;padding:14px 16px;border:1px solid var(--md-border);border-radius:12px;text-decoration:none;background:#172333;color:var(--md-blue)}
.md-action-grid span{color:var(--md-muted);font-size:12px}
.md-filters{display:flex;flex-wrap:wrap;gap:10px;align-items:end;margin:16px 0}
.md-filters label{display:flex;flex-direction:column;gap:4px;flex:1 1 125px;min-width:0;font-size:12px;color:var(--md-muted);font-weight:600}
.md-filters label:first-child{flex-basis:190px}
body:has(.md-nav) input:not([type="hidden"]):not([type="range"]),body:has(.md-nav) select,body:has(.md-nav) textarea,.md-filters input,.md-filters select{background:#101823;color:var(--md-text);border:1px solid #3b4b60;border-radius:8px;padding:9px 11px;max-width:100%;font:inherit}
.md-filters input,.md-filters select{width:100%;min-height:40px}
body:has(.md-nav) button:not(.md-sort),.md-secondary,.md-shortcuts button{border:1px solid #415d7c;border-radius:8px;padding:10px 14px;font:inherit;font-weight:650;background:#234162;color:#edf5ff;cursor:pointer}
body:has(.md-nav) button:not(.md-sort):hover{background:#31577e}
body:has(.md-nav) button:disabled{opacity:.5;cursor:not-allowed}
.md-filters output{flex-basis:100%;font-size:12px;color:var(--md-muted)}
.md-shortcuts{display:flex;flex-wrap:wrap;gap:8px;margin:18px 0 8px}
.md-table-wrap{overflow:auto;max-height:68vh;border:1px solid var(--md-border);border-radius:10px;overscroll-behavior:contain}
.md-table{font-size:13px;width:100%;border-collapse:separate;border-spacing:0;font-variant-numeric:tabular-nums}
.md-table thead th{position:sticky;top:0;z-index:2;background:#202c3b;border-bottom:1px solid #3a4b60;padding:0;color:var(--md-muted)}
.md-sort{display:block;width:100%;background:transparent!important;color:var(--md-muted)!important;border:0!important;border-radius:0!important;text-align:inherit;padding:12px 10px!important;font:inherit!important;font-size:12px!important;font-weight:650!important;cursor:pointer;white-space:nowrap}
.md-sort span{opacity:.55}
.md-table td{padding:10px 11px;border-bottom:1px solid #263446}
.md-table tr:nth-child(even){background:#192230}
.md-table tr:hover{background:#233348}
.md-table td:first-child,.md-table th:first-child{position:sticky;left:0;z-index:1;background:#192433;text-align:left;min-width:120px}
.md-table th:first-child{z-index:3;background:#202c3b}
.md-table td:first-child strong{font-weight:650}
.md-sub{margin:3px 0 0}
.md-bid-link{display:block;font-size:11px;color:var(--md-blue);text-decoration:none;margin-top:3px}
.md-status{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;border:1px solid #405064;border-radius:6px;font-size:11px;font-weight:650;padding:4px 7px;background:#243244;color:#bdcadd}
.md-status i{width:6px;height:6px;border-radius:100%;background:currentColor}
.md-starter{color:var(--md-green);background:#17342e;border-color:#31564c}
.md-alternative,.md-not_listed,.md-bench,.md-doubtful{color:var(--md-amber);background:#393024;border-color:#665235}
.md-out{color:var(--md-red);background:#3a252e;border-color:#6b414d}
.md-empty{padding:20px;border:1px dashed var(--md-border);border-radius:10px;color:var(--md-muted)}
.md-plan{border:1px solid var(--md-border);border-radius:12px;padding:14px 16px;margin:10px 0;background:#192433}
.md-plan summary{display:flex;gap:16px;justify-content:space-between;align-items:center;cursor:pointer;flex-wrap:wrap}
.md-plan summary strong{font-size:20px}
.md-plan summary span:first-child{font-weight:650;flex:1}
.md-pitch{max-width:760px;margin:18px auto;background:repeating-linear-gradient(0deg,#1d503f 0,#1d503f 55px,#225943 55px,#225943 110px);border:1px solid #5b8c76;border-radius:12px;padding:16px 6px;position:relative}
.md-pitch-line{display:flex;justify-content:center;align-items:center;gap:clamp(5px,2vw,24px);margin:8px 0;min-height:74px}
.md-pitch-player{flex:1;max-width:125px;min-width:0;display:flex;flex-direction:column;align-items:center;font-size:12px;text-align:center;color:#fff}
.md-pitch-player strong{max-width:100%;overflow-wrap:anywhere}
.md-shirt{display:flex;align-items:center;justify-content:center;width:34px;height:32px;background:#e1ebdf;color:#174b36;clip-path:polygon(25% 0,40% 10%,60% 10%,75% 0,100% 25%,86% 54%,76% 45%,76% 100%,24% 100%,24% 45%,14% 54%,0 25%);font-size:9px;font-weight:800;margin-bottom:4px}
.md-pitch-player small{color:#e0ede6;font-variant-numeric:tabular-nums}
.good{color:var(--md-green)!important}.bad{color:var(--md-red)!important}.muted{color:var(--md-muted)!important}
.md-active [hidden]{display:none!important}
.md-active a:focus-visible,.md-active button:focus-visible,.md-active input:focus-visible,.md-active select:focus-visible{outline:2px solid #a4caff;outline-offset:3px}
.md-active .runrow{padding:12px 0;flex-wrap:wrap}
.md-active .loglink{border-color:var(--md-border);background:#1b2939;color:var(--md-blue)}
@media(max-width:700px){.md-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.md-metric{padding:12px}.md-metric strong{font-size:19px}.md-nav{margin:0 -4px 12px}.md-table-wrap{max-height:65vh}.md-filters label{flex-basis:calc(50% - 10px)}.md-table td{padding:9px}.md-plan summary{gap:7px}.md-pitch-player{font-size:10px}}
@media(max-width:350px){.md-metrics{grid-template-columns:1fr}}
@media print{.md-nav,.md-filters,.md-shortcuts,.md-bid-link{display:none!important}.md-table-wrap{max-height:none;overflow:visible}.md-active section[hidden]{display:block!important}}
"""

SCRIPT=r"""
(function(){
'use strict';
function init(){
 const nav=document.querySelector('.md-nav');if(!nav)return;
 const sections=Array.from(document.querySelectorAll('section'));
 for(const s of sections){
   const h=s.querySelector('h2');const label=(h&&h.textContent||'').trim();
   if(/^Manuelles Gebot/i.test(label)&&!s.id)s.id='bid-panel';
   if(/^ChatGPT/i.test(label)&&!s.id)s.id='chatgpt-panel';
   if(/^Run-Historie/i.test(label)&&!s.id)s.id='history';
   if(/^Analyse$/i.test(label)&&!s.id)s.id='analysis';
 }
 const links=Array.from(nav.querySelectorAll('[data-tab]'));
 const views=new Map();
 for(const a of links){const id=a.dataset.tab,s=document.getElementById(id);if(s){views.set(id,s)}else{a.hidden=true}}
 if(!views.has('overview'))return;
 // Move the existing nav above the original analysis form, preserving every form and handler.
 const first=Array.from(views.values()).sort((a,b)=>a.compareDocumentPosition(b)&Node.DOCUMENT_POSITION_FOLLOWING?-1:1)[0];
 if(first&&first.parentNode)first.parentNode.insertBefore(nav,first);
 document.body.classList.add('md-active');
 function activate(id,hash=true){
   if(!views.has(id))id='overview';
   for(const [k,s] of views)s.hidden=k!==id;
   for(const a of links){if(a.dataset.tab===id)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')}
   if(hash&&location.hash!=='#'+id)history.replaceState(null,'','#'+id);
   if(hash)views.get(id).scrollIntoView({block:'start',behavior:'instant'});
 }
 function fromHash(){const id=location.hash.slice(1);activate(views.has(id)?id:'overview',false)}
 window.addEventListener('hashchange',fromHash);
 fromHash();
 document.addEventListener('click',function(e){
   const action=e.target.closest('a[data-tab],a[data-player]');if(!action)return;
   if(action.dataset.player){
     if(!views.has('bid-panel'))return;
     e.preventDefault();activate('bid-panel');
     const panel=views.get('bid-panel');
     const input=panel.querySelector('input[name="player"],input[name="player_id"],input[name="playerId"]');
     let feedback=panel.querySelector('.md-bid-feedback');
     if(!feedback){feedback=document.createElement('p');feedback.className='md-bid-feedback muted';feedback.setAttribute('role','status');panel.append(feedback)}
     const value=action.dataset.player;
     if(input&&/^\d+$/.test(value)){
       input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));
       const amount=panel.querySelector('input[name="amount"]');if(amount)amount.value='';
       feedback.textContent=action.dataset.name+' · Spieler-ID '+value+' übernommen. Betrag eingeben und selbst prüfen.';
       (amount||input).focus();
     }else{
       feedback.textContent=action.dataset.name+' · Spieler-ID '+value+' (bitte manuell eintragen).';
     }
     return;
   }
   if(views.has(action.dataset.tab)){e.preventDefault();activate(action.dataset.tab)}
 });
 function attach(box){
   const table=document.getElementById(box.dataset.table),body=table&&table.tBodies[0];if(!body)return;
   const controls=Array.from(box.querySelectorAll('[data-filter]'));
   const state=()=>Object.fromEntries(controls.map(c=>[c.dataset.filter,c.value]));
   function draw(){
     const f=state();const q=(f.q||'').trim().toLocaleLowerCase('de');
     const hasPrice=f.price!==''&&f.price!==undefined&&Number.isFinite(Number(f.price));
     let count=0;
     for(const row of body.rows){
       const d=row.dataset;const match=(!q||row.textContent.toLocaleLowerCase('de').includes(q))&&(!f.position||d.position===f.position)&&(!f.status||d.status===f.status)&&(!f.owner||d.owner===f.owner)&&(!hasPrice||d.price!==''&&Number.isFinite(Number(d.price))&&Number(d.price)<=Number(f.price))&&(!f.selection||f.selection==='off'&&d.market==='no'||f.selection==='bench'&&d.selection==='not_selected'||f.selection==='p2p'&&d.p2p==='yes');
       row.hidden=!match;if(match)count++;
     }
     const out=box.querySelector('[data-count]');if(out)out.textContent=count+' von '+body.rows.length+' Spielern';
   }
   controls.forEach(c=>c.addEventListener('input',draw));
   box.querySelector('[data-reset]')?.addEventListener('click',()=>{controls.forEach(c=>c.value='');draw()});
   if(table.id==='opponents-table')document.querySelectorAll('[data-preset]').forEach(b=>b.addEventListener('click',()=>{controls.forEach(c=>c.value=c.dataset.filter==='selection'?b.dataset.preset:'');draw()}));
   draw();
 }
 document.querySelectorAll('.md-filters').forEach(attach);
 for(const table of document.querySelectorAll('.md-table')){
   const body=table.tBodies[0];if(!body)continue;
   for(const button of table.querySelectorAll('.md-sort')){
     button.addEventListener('click',()=>{
       const col=Number(button.dataset.col),th=button.closest('th'),dir=th.getAttribute('aria-sort')==='descending'?1:-1;
       for(const h of table.querySelectorAll('th'))h.removeAttribute('aria-sort');
       th.setAttribute('aria-sort',dir===1?'ascending':'descending');
       const rows=Array.from(body.rows);
       rows.sort((a,b)=>{
         const ca=a.cells[col],cb=b.cells[col],x=ca.dataset.sort,y=cb.dataset.sort;
         if(x!==''&&y!=='')return dir*(Number(x)-Number(y));
         if((x!=='')!==(y!==''))return x!==''?-1:1;
         const sa=ca.textContent.trim(),sb=cb.textContent.trim();
         const missing=v=>v==='–'||v==='Unbekannt'||v==='';
         if(missing(sa)!==missing(sb))return missing(sa)?1:-1;
         return dir*sa.localeCompare(sb,'de',{numeric:true});
       });
       rows.forEach(r=>body.appendChild(r));
     });
   }
 }
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init,{once:true});else init();
})();
"""

SCRIPT += r"""

(function(){
'use strict';
function startPlanner(){
 const root=document.getElementById('md-transfer-planner');if(!root)return;
 const data=JSON.parse(root.dataset.plan), own=data.players.filter(p=>p.group==='own'), market=data.players.filter(p=>p.group==='market'), by=new Map(data.players.map(p=>[p.player_id,p]));
 const buys=new Map(), locks=new Set(), excluded=new Set(), sale=new Map();
 const valid=x=>typeof x==='number'&&Number.isFinite(x), euro=x=>valid(x)?Math.round(x).toLocaleString('de-DE')+' €':'–', pts=x=>valid(x)?x.toLocaleString('de-DE',{maximumFractionDigits:2}):'–';
 const pos={1:'TW',2:'ABW',3:'MF',4:'ST'}, forms=[[3,4,3],[3,5,2],[4,3,3],[4,4,2],[4,5,1],[5,2,3],[5,3,2],[5,4,1]];
 const el=(tag,txt,cls)=>{const e=document.createElement(tag);if(txt!==undefined)e.textContent=txt;if(cls)e.className=cls;return e};
 const button=(txt,fn)=>{const b=el('button',txt);b.type='button';b.addEventListener('click',fn);return b};
 function input(value,fn,min=0){const e=el('input');e.type='number';e.step='1';e.min=String(min);e.value=valid(value)?String(Math.round(value)):'';e.addEventListener('change',()=>fn(e.value===''?null:Number(e.value)));return e}
 function label(txt,control){const l=el('label',txt);l.append(control);return l}
 let balance=data.balance, bonus=0, reserve=0, mode='expected', includeBids=true, haircut=0, latestXI=[], manual=false;
 const knownBids=new Map(data.bids.map(b=>[String(b.id),b.amount]));
 const controls=el('div',undefined,'md-filters'), metrics=el('div',undefined,'tp-metrics'), pitch=el('div',undefined,'md-pitch tp-pitch'), info=el('p',undefined,'tp-info'), purchaseInfo=el('p',undefined,'tp-info'), grid=el('div',undefined,'tp-board'), ownBox=el('div'), expandedBox=el('div'), marketBox=el('div'), sellsBox=el('div');
 const search=el('input');search.type='search';search.placeholder='Spieler suchen …';search.addEventListener('input',()=>renderMarket());
 const select=el('select');for(const [v,t] of [['expected','Normale Prognose'],['robust_expected','Robuste Prognose'],['raw','Historischer Schnitt'],['robust_avg','Robuster Schnitt']]){const o=el('option',t);o.value=v;select.append(o)}
 select.onchange=()=>{mode=select.value;draw()};
 const chk=el('input');chk.type='checkbox';chk.checked=true;chk.onchange=()=>{includeBids=chk.checked;draw()};
 const reset=button('Plan zurücksetzen',()=>{buys.clear();locks.clear();excluded.clear();sale.clear();manual=false;draw()});
 controls.append(label('Kontostand (€)',input(balance,v=>{balance=v;draw()},-1e9)),label('Bonus bis Deadline (€)',input(0,v=>{bonus=Math.max(0,v??0);draw()})),label('Sicherheitspuffer (€)',input(0,v=>{reserve=Math.max(0,v??0);draw()})),label('Verkaufsabschlag (%)',input(0,v=>{haircut=Math.max(0,Math.min(100,v??0));draw()})),label('Punktebasis',select),label('Weitere offene Gebote reservieren',chk),reset);
 function panel(title,sub,content,extra){const p=el('div',undefined,'tp-panel');p.append(el('h3',title),el('p',sub,'muted'));if(extra)p.append(extra);p.append(content);return p}
 const center=panel('Startelf','Spieler aus den Listen auf einen Platz oder eine Positionsreihe ziehen. Fixierte Spieler bleiben in der Elf.',pitch);
 center.classList.add('tp-center');center.append(info,purchaseInfo);
 const left=el('div',undefined,'tp-side'), right=el('div',undefined,'tp-side');
 left.append(panel('Wahrer Kader','Unveränderter Bestand aus dem letzten Run.',ownBox),panel('Transfermarkt','Kauf erst nach Bestätigung simuliert.',marketBox,search));
 right.append(panel('Erweiterter Kader','Bestand nach simulierten Käufen und Verkäufen.',expandedBox),panel('Verkaufskandidaten','Automatisch ermittelt. Preise bearbeitbar.',sellsBox));
 grid.append(left,center,right);
 const settings=el('details',undefined,'tp-settings');settings.append(el('summary','Finanz- und Modelleinstellungen'),controls);
 root.append(el('h3','Transferstudio'),el('p','Drag-and-drop · ausschließlich Simulation · keine echten Transfers','muted'),metrics,settings,grid);
 const dialog=el('dialog',undefined,'tp-dialog');root.append(dialog);
 let pending=null;
 const score=p=>valid(p[mode])?p[mode]:mode==='robust_expected'?p.expected:mode==='robust_avg'?p.raw:null;
 const sellPrice=p=>sale.has(p.player_id)?sale.get(p.player_id):valid(p.mv)?Math.floor(p.mv*(1-haircut/100)):null;
 function drag(node,p){node.draggable=true;node.addEventListener('dragstart',e=>{e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',p.player_id);root.classList.add('tp-dragging')});node.addEventListener('dragend',()=>root.classList.remove('tp-dragging'))}
 function dropZone(node,fn){node.addEventListener('dragover',e=>{e.preventDefault();e.dataTransfer.dropEffect='move'});node.addEventListener('drop',e=>{e.preventDefault();e.stopPropagation();root.classList.remove('tp-dragging');fn(e.dataTransfer.getData('text/plain'))})}
 function confirmDrop(id,target=null,rowPos=null){
  const p=by.get(id);if(!p||id===target)return;
  if(rowPos!==null&&p.position!==rowPos){info.textContent='Position passt nicht. Ziehe '+p.name+' in die Reihe '+(pos[p.position]||'?')+'.';return}
  if(latestXI.some(x=>x.player_id===id)&&!target&&locks.has(id))return;
  const isNew=p.group==='market'&&!buys.has(id), replaced=target?by.get(target):null;
  if(replaced&&replaced.position!==p.position){info.textContent='Nur Spieler derselben Position können direkt ersetzt werden.';return}
  pending={id,target,isNew};
  dialog.replaceChildren(el('h3',isNew?'Simulierten Kauf bestätigen':'Aufstellungsänderung bestätigen'),el('p',p.name+' · '+pos[p.position]+' · '+pts(score(p))+' P'),el('p','Marktwert: '+euro(p.mv)+(replaced?' · ersetzt '+replaced.name:''),'muted'));
  let price=null;
  if(isNew){price=el('input');price.type='number';price.min='1';price.step='1';price.value=valid(p.mv)?String(Math.round(p.mv)):'';dialog.append(label('Kaufpreis in Euro',price))}
  const note=el('p','','muted'), actions=el('div',undefined,'tp-dialog-actions');
  const ok=button('Bestätigen & optimieren',()=>{
   if(!pending)return;
   if(isNew){const v=Number(price.value);if(!valid(v)||v<=0||!Number.isSafeInteger(v)){note.textContent='Bitte einen gültigen Kaufpreis eingeben.';return}buys.set(id,v)}
   if(target){locks.delete(target);excluded.add(target)}
   excluded.delete(id);locks.add(id);manual=true;pending=null;dialog.close();draw();
  });
  actions.append(button('Abbrechen',()=>{pending=null;dialog.close()}),ok);dialog.append(note,actions);
  if(price){const update=()=>{const v=Number(price.value);note.textContent=valid(p.mv)&&p.mv>0&&v>0?'Overpay: '+((v/p.mv-1)*100).toLocaleString('de-DE',{maximumFractionDigits:1})+' %':''};price.addEventListener('input',update);update()}
  dialog.showModal();
 }
 dialog.addEventListener('cancel',()=>{pending=null});
 dropZone(pitch,id=>confirmDrop(id));
 function removeFromXI(id){const p=by.get(id);if(!p)return;dialog.replaceChildren(el('h3','Spieler aus Startelf entfernen?'),el('p',p.name+' bleibt im simulierten Bestand, sofern die Finanzoptimierung keinen Verkauf erfordert.'));const actions=el('div',undefined,'tp-dialog-actions');actions.append(button('Abbrechen',()=>dialog.close()),button('Bestätigen',()=>{locks.delete(id);excluded.add(id);manual=true;dialog.close();draw()}));dialog.append(actions);dialog.showModal()}
 dropZone(expandedBox,removeFromXI);
 function cancelBuy(id){const p=by.get(id);dialog.replaceChildren(el('h3','Simulierten Kauf zurücknehmen?'),el('p',p.name));const actions=el('div',undefined,'tp-dialog-actions');actions.append(button('Abbrechen',()=>dialog.close()),button('Bestätigen',()=>{buys.delete(id);locks.delete(id);excluded.delete(id);dialog.close();draw()}));dialog.append(actions);dialog.showModal()}
 dropZone(marketBox,id=>{if(buys.has(id))cancelBuy(id)});
 function table(container,players,kind){
  container.replaceChildren();if(!players.length){container.append(el('p',kind==='sell'?'Keine Verkäufe erforderlich.':'Keine Spieler vorhanden.','muted'));return}
  const wrap=el('div',undefined,'tp-table-wrap'), t=el('table',undefined,'tp-table'), head=el('thead'), hr=el('tr');
  for(const name of ['Spieler','MW','Kauf / Verkauf (€)','Ø','Robust','Prog.'])hr.append(el('th',name));head.append(hr);t.append(head);
  const body=el('tbody');for(const p of players){
   const id=p.player_id,tr=el('tr'), name=el('td'), title=el('strong',p.name);name.append(title,el('small',(pos[p.position]||'?')+(locks.has(id)?' · Fixiert':'')+(buys.has(id)?' · Neu':''),'muted'));tr.append(name,el('td',euro(p.mv)));
   const price=el('td');if(kind==='sell'){price.append(input(sellPrice(p),v=>{sale.set(id,v!==null&&v>=0?v:null);draw()}))}
   else if(buys.has(id)){price.append(input(buys.get(id),v=>{if(valid(v)&&v>0&&Number.isSafeInteger(v))buys.set(id,v);draw()}))}
   else if(kind==='market'){price.textContent=euro(p.mv)}
   else {price.append(input(sellPrice(p),v=>{sale.set(id,v!==null&&v>=0?v:null);draw()}))}
   if(kind==='own'&&p.selected)name.append(el('small','Aktuelle XI','muted'));
   tr.append(price,el('td',pts(p.raw)),el('td',pts(p.robust_avg)),el('td',pts(p.expected)));drag(tr,p);body.append(tr)
  }t.append(body);wrap.append(t);container.append(wrap)
 }
 function renderMarket(){const q=search.value.toLocaleLowerCase('de');table(marketBox,market.filter(p=>!buys.has(p.player_id)&&String(p.name).toLocaleLowerCase('de').includes(q)).sort((a,b)=>(score(b)??-Infinity)-(score(a)??-Infinity)),'market')}
 function draw(){
  metrics.replaceChildren();pitch.replaceChildren();info.textContent='';purchaseInfo.textContent='';
  table(ownBox,own,'own');renderMarket();
  const tile=(title,value,sub='',cls='')=>{const x=el('div',undefined,'tp-metric');x.append(el('small',title),el('strong',value,cls),el('small',sub));metrics.append(x)};
  const costs=[...buys.values()], purchase=costs.every(x=>valid(x)&&x>=0)?costs.reduce((a,b)=>a+b,0):null;
  let otherBids=0;
  if(includeBids){if(data.bid_count===0)otherBids=0;else if(valid(data.bid_total)&&data.bids.length===data.bid_count)otherBids=[...knownBids].filter(([id])=>!buys.has(id)).reduce((s,[id,v])=>s+v,0);else otherBids=null}
  tile('Kontostand',euro(balance),'Ausgangswert');tile('Käufe',euro(purchase),'Weitere Gebote: '+euro(otherBids));
  const all=[...own,...[...buys.keys()].map(id=>by.get(id))];
  table(expandedBox,all,'expanded');table(sellsBox,[],'sell');
  const cashKnown=valid(balance)&&valid(purchase)&&valid(otherBids), cash=cashKnown?balance+bonus-purchase-otherBids:null, required=cashKnown?Math.max(0,reserve-cash):Infinity;
  const forced=[...locks].map(id=>by.get(id)), optional=all.filter(p=>!locks.has(p.player_id)&&!excluded.has(p.player_id)&&valid(score(p)));
  if(forced.some(p=>!valid(score(p)))){info.textContent='Mindestens ein Pflichtspieler hat keine Punkteprognose.';return}
  let best=null,fallback=null,nodes=0,limited=false;
  const maxNodes=250000;
  function candidate(xi){
   const ids=new Set(xi.map(p=>p.player_id)),bench=own.filter(p=>!ids.has(p.player_id)),sum=xi.reduce((s,p)=>s+score(p),0),maxSale=bench.reduce((s,p)=>s+Math.max(0,sellPrice(p)??0),0);
   const item={xi,bench,sum,maxSale};
   if(!fallback||sum>fallback.sum)fallback=item;
   if(cashKnown&&cash+maxSale>=reserve&&(!best||sum>best.sum+1e-8||Math.abs(sum-best.sum)<1e-8&&maxSale>best.maxSale))best=item;
  }
  for(const f of forms){
   const need=[1,...f];for(const p of forced)need[p.position-1]--;
   if(need.some(x=>x<0)||forced.some(p=>!pos[p.position]))continue;
   const groups=[1,2,3,4].map(k=>optional.filter(p=>p.position===k));
   function walk(g,i,left,xi){
    if(++nodes>maxNodes){limited=true;return}
    if(g===4){candidate(xi);return}
    if(left===0){walk(g+1,0,need[g+1]??0,xi);return}
    if(groups[g].length-i<left||limited)return;
    for(let j=i;j<=groups[g].length-left&&!limited;j++)walk(g,j+1,left-1,[...xi,groups[g][j]]);
   }
   walk(0,0,need[0],forced);if(limited)break;
  }
  let plan=best||fallback;
  if(!manual&&!buys.size){const selected=own.filter(p=>p.selected);if(selected.length===11){const ids=new Set(selected.map(p=>p.player_id));const bench=own.filter(p=>!ids.has(p.player_id));plan={xi:selected,bench,sum:selected.every(p=>valid(score(p)))?selected.reduce((s,p)=>s+score(p),0):null,maxSale:bench.reduce((s,p)=>s+Math.max(0,sellPrice(p)??0),0)}}}
  if(!plan){latestXI=[];info.textContent='Keine gültige Elf mit den gewählten Pflichtspielern. Ziehe einen Spieler zurück in den erweiterten Kader.';for(const p of forced){const card=el('div',p.name,'tp-player');drag(card,p);pitch.append(card)}return}
  latestXI=plan.xi;
  let sold=[],proceeds=0,saleLimited=false;
  const available=plan.bench.filter(p=>valid(sellPrice(p))&&sellPrice(p)>=0);
  const feasible=cashKnown&&cash+plan.maxSale>=reserve;
  if(feasible){
   let choice=null,visits=0;
   function subset(i,list,total){
    if(++visits>250000){saleLimited=true;return}
    if(total>=required){if(!choice||list.length<choice.list.length||list.length===choice.list.length&&total<choice.total)choice={list,total};return}
    if(i===available.length||choice&&list.length>=choice.list.length||saleLimited)return;
    subset(i+1,[...list,available[i]],total+sellPrice(available[i]));subset(i+1,list,total)
   }
   subset(0,[],0);sold=choice?choice.list:[...available];proceeds=sold.reduce((s,p)=>s+sellPrice(p),0)
  }else if(cashKnown){sold=available;proceeds=plan.maxSale}
  if(!manual&&!buys.size){sold=[];proceeds=0}
  const remain=all.filter(p=>!sold.includes(p)), totalMV=own.every(p=>valid(p.mv))?own.reduce((s,p)=>s+p.mv,0):null;
  const newMV=remain.every(p=>valid(p.mv))?remain.reduce((s,p)=>s+p.mv,0):null;
  tile('Verkäufe',euro(proceeds),sold.length+' Spieler');tile('Restbudget',euro(cashKnown?cash+proceeds:null),'Bis Spieltagsbeginn',cashKnown&&cash+proceeds>=reserve?'good':'bad');tile('XI-Punkte',pts(plan.sum),'Ø '+pts(valid(plan.sum)?plan.sum/11:null)+' / Spieler');tile('Kaderwert',euro(newMV),remain.length+' Spieler');
  const robustFallback=mode.startsWith('robust')?plan.xi.filter(p=>!valid(p[mode])).length:0;
  info.textContent=(!cashKnown?'Finanzdaten unvollständig – offene Gebote prüfen.':!manual&&!buys.size?'Aktuelle Startelf. Ziehe einen Spieler hinein, um die Optimierung zu starten.':feasible?'Finanzierbare Elf · maximale Punkte, danach möglichst wenige Verkäufe.':'Fehlbetrag: '+euro(Math.max(0,reserve-cash-proceeds)))+(limited||saleLimited?' · Suchlimit erreicht; Optimum nicht garantiert.':'')+(robustFallback?' · '+robustFallback+' normale Ersatzwerte.':'');
  if(cashKnown&&valid(totalMV)){
   const before=balance-purchase-otherBids, after=before+proceeds;
   const mvAfterSales=totalMV-sold.reduce((s,p)=>s+(p.mv??0),0);
   const cap=.33*totalMV, capAfter=.33*mvAfterSales;
   const nowOK=before>=-cap, salesOK=after>=-capAfter;
   purchaseInfo.textContent='33%-Grenze (vereinfachter Check ohne Anmeldebonus): '+(nowOK?'Käufe vor Verkäufen rechnerisch möglich.':salesOK?'Erst Verkäufe abschließen.':'Auch nach geplanten Verkäufen nicht ausreichend.')+' Kaufspielraum vor Verkäufen: '+euro(Math.max(0,balance+cap-otherBids))+'. Tatsächliche App-Grenze prüfen.';
   purchaseInfo.classList.toggle('bad',!nowOK&&!salesOK);
  }else purchaseInfo.textContent='33%-Grenze mangels vollständiger Finanzdaten nicht prüfbar.';
  table(expandedBox,remain,'expanded');table(sellsBox,sold,'sell');
  for(const k of [4,3,2,1]){
   const line=el('div',undefined,'md-pitch-line tp-line');line.append(el('span',pos[k],'tp-position'));dropZone(line,id=>confirmDrop(id,null,k));
   for(const p of plan.xi.filter(p=>p.position===k)){
    const card=el('div',undefined,'tp-player'+(locks.has(p.player_id)?' tp-locked':'')+(buys.has(p.player_id)?' tp-new':''));card.append(el('small',locks.has(p.player_id)?'FIXIERT':buys.has(p.player_id)?'NEU':pos[k]),el('strong',p.name),el('span',pts(score(p))+' P'));drag(card,p);dropZone(card,id=>confirmDrop(id,p.player_id,k));line.append(card)
   }pitch.append(line)
  }
 }
 draw();
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',startPlanner,{once:true});else startPlanner();
})();

"""
