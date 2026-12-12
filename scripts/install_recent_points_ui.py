"""Read-only recent-points panel and safe local dashboard installer."""
import html
import json
import math
import re
import shutil
import sys
from pathlib import Path
from datetime import datetime

FIELDS = ("player_id", "player", "team", "position", "own_squad", "on_market",
          "opponent_manager", "availability_status", "live_mv", "last5_appearances_avg",
          "last5_matchdays_avg", "last5_weighted_avg", "season_avg", "start_60min_pct",
          "daily_mv_pct", "fixture_score", "player_standard")

def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None

def parse(text):
    if "=== GENERAL PLAYER SCORE ===" not in text:
        return []
    lines = text.rsplit("=== GENERAL PLAYER SCORE ===", 1)[1].splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("player_id ") and "last5_weighted_avg" in line:
            columns = list(re.finditer(r"\S+", line))
            names = [m.group() for m in columns]
            if not set(FIELDS).issubset(names):
                return []
            ends = [0] + [m.end() for m in columns]
            result = []
            for row in lines[i+1:]:
                if not re.match(r"^\s*\d+\s", row):
                    break
                values = {name: row[ends[j]:ends[j+1]].strip() for j, name in enumerate(names)}
                if values["own_squad"] not in ("True", "False") or values["on_market"] not in ("True", "False"):
                    return []
                result.append({k: (number(values[k]) if k in FIELDS[8:] else values[k]) for k in FIELDS})
            return result
    return []

def latest(root):
    paths = list((root/"runs").glob("*.txt")) + list((root/"logs").glob("advisor-*.log"))
    for path in sorted(paths, key=lambda p:p.stat().st_mtime, reverse=True):
        try:
            if path.stat().st_size > 20_000_000:
                continue
            text = path.read_text(errors="replace")
            codes = re.findall(r"^Exit-Code:\s*(\d+)\s*$", text, re.M)
            if codes:
                if codes[-1] != "0":
                    continue
            elif not re.search(r"^API statistics:.*runtime=.*s\s*$", text, re.M):
                continue
            rows = parse(text)
            if rows:
                return path, rows
        except OSError:
            continue
    return None, []

SCRIPT = r"""
(function(){
const box=document.getElementById('recent-points');
if(!box)return;
const rows=JSON.parse(box.querySelector('script[type="application/json"]').textContent);
const weight=box.querySelector('#rp-weight'), group=box.querySelector('#rp-group'), sort=box.querySelector('#rp-sort'), search=box.querySelector('#rp-search'), body=box.querySelector('tbody');
const fmt=(v,d=2)=>v===null||!Number.isFinite(v)?'–':v.toLocaleString('de-DE',{minimumFractionDigits:d,maximumFractionDigits:d});
const clamp=v=>Math.max(0,Math.min(100,v));
function calc(p){
 const a=p.last5_appearances_avg,b=p.last5_matchdays_avg,w=Number(weight.value)/100;
 const avg=w===0?b:w===1?a:a===null||b===null?null:a*w+b*(1-w);
 const value=avg!==null&&p.live_mv>0?avg/(p.live_mv/1e6):null;
 const parts=[avg===null?null:clamp(avg/150*100),p.start_60min_pct===null?null:clamp(p.start_60min_pct),p.fixture_score,p.daily_mv_pct===null?null:clamp(50+50*p.daily_mv_pct/3),value===null?null:clamp(value/10*100),p.season_avg===null?null:clamp(p.season_avg/150*100)];
 const weights=[20,20,20,15,15,10]; let sum=0,coverage=0;
 parts.forEach((v,i)=>{if(v!==null&&Number.isFinite(v)){sum+=v*weights[i];coverage+=weights[i]}});
 return {...p,avg,value,score:coverage?sum/coverage:null,coverage};
}
function draw(){
 box.querySelector('#rp-label').textContent=weight.value+' % Einsätze / '+(100-Number(weight.value))+' % Spieltage';
 const q=search.value.toLowerCase(),g=group.value,k=sort.value;
 const list=rows.filter(p=>(g==='all'||g==='own'&&p.own_squad==='True'||g==='market'&&p.on_market==='True'||g==='opponents'&&p.opponent_manager!=='NaN'&&p.opponent_manager!=='None'&&p.own_squad!=='True')&&[p.player,p.team,p.opponent_manager].join(' ').toLowerCase().includes(q)).map(calc);
 list.sort((a,b)=>(b[k]??-Infinity)-(a[k]??-Infinity)||a.player.localeCompare(b.player));
 body.replaceChildren();
 for(const p of list){
  const tr=document.createElement('tr');
  const owner=p.own_squad==='True'?'Mein Kader':p.opponent_manager==='NaN'?'–':p.opponent_manager;
  const cells=[p.player,p.team,owner,p.on_market==='True'?'Ja':'–',p.availability_status,fmt(p.live_mv===null?null:p.live_mv/1e6),fmt(p.last5_appearances_avg),fmt(p.last5_matchdays_avg),fmt(p.avg),fmt(p.value),fmt(p.score),p.coverage+' %'];
  for(const v of cells){const td=document.createElement('td');td.textContent=v;tr.append(td)}body.append(tr);
 }
 box.querySelector('#rp-count').textContent=list.length+' Spieler';
}
[weight,group,sort,search].forEach(e=>e.addEventListener('input',draw));
box.querySelector('#rp-reset').addEventListener('click',()=>{weight.value=40;draw()});
draw();
})();
"""

def render(root):
    try:
        path, rows = latest(Path(root))
    except OSError:
        path, rows = None, []
    if not rows:
        return '<section id="recent-points"><h2>Spielerbewertung</h2><p>Noch kein erfolgreicher Run mit neuen Punktedurchschnitten gefunden.</p></section>'
    payload = json.dumps(rows, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    headers = ["Spieler","Verein","Manager","Markt","Status","MW Mio. €","Ø Einsätze","Ø Spieltage","Ø gewichtet","Pkt./Mio.","Score","Abdeckung"]
    return ('<section id="recent-points"><h2>Spielerbewertung</h2><p class="muted">Quelle: '+html.escape(path.name)+
            ' · Historische Punkte, keine Live-Prognose. Gewichtung gilt nur für diese Ansicht. Score wird mit den sechs Kriterien neu berechnet; fehlende Werte bleiben unbekannt.</p>'
            '<p><label for="rp-weight" id="rp-label">40 % Einsätze / 60 % Spieltage</label><br>'
            '<input id="rp-weight" type="range" min="0" max="100" step="5" value="40"> '
            '<button type="button" id="rp-reset">40/60 zurücksetzen</button></p>'
            '<p><select id="rp-group" aria-label="Spielergruppe"><option value="market">Transfermarkt</option><option value="own">Mein Kader</option><option value="opponents">Gegner</option><option value="all">Alle</option></select> '
            '<select id="rp-sort" aria-label="Sortierung"><option value="score">Spieler-Score</option><option value="avg">Gewichtete Punkte</option><option value="value">Punkte/Mio.</option><option value="live_mv">Marktwert</option></select> '
            '<input id="rp-search" placeholder="Spieler, Verein, Manager" aria-label="Suche"> <span id="rp-count"></span></p>'
            '<div class="scroll"><table><thead><tr>'+''.join('<th>'+h+'</th>' for h in headers)+
            '</tr></thead><tbody></tbody></table></div><script type="application/json">'+payload+'</script><script>'+SCRIPT+'</script></section>')

def install():
    root=Path.cwd()
    dashboard=root/"local_ui/dashboard.py"
    source=dashboard.read_text()
    marker="# RECENT_POINTS_UI_V1"
    if marker not in source:
        if not re.search(r"^def render\(root\):",source,re.M):
            raise SystemExit("Dashboard render(root) not recognized; no changes made.")
        updated=source+'''
# RECENT_POINTS_UI_V1
try:
    from .recent_points_ui import render as render_recent_points
except ImportError:
    from recent_points_ui import render as render_recent_points
_render_dashboard_original = render
def render(root):
    return _render_dashboard_original(root) + render_recent_points(root)
'''
        compile(updated,str(dashboard),"exec")
    else:
        updated=source
    module=root/"local_ui/recent_points_ui.py"
    raw=Path(__file__).read_text()
    compile(raw,str(module),"exec")
    backup=root/".advisor-backups"/("recent-ui-"+datetime.now().strftime("%Y%m%d-%H%M%S"))
    backup.mkdir(parents=True,exist_ok=True)
    shutil.copy2(dashboard,backup/"dashboard.py")
    if module.exists(): shutil.copy2(module,backup/"recent_points_ui.py")
    for path,data in ((module,raw),(dashboard,updated)):
        temp=path.with_suffix(".tmp")
        temp.write_text(data)
        temp.replace(path)
    path,rows=latest(root)
    print("WebUI installed. Backup:",backup)
    print("Parsed players:",len(rows),"Source:",path)
    print("Restart existing WebUI process/app only when idle.")

if __name__=="__main__":
    if "--install" in sys.argv:
        install()
    else:
        path,rows=latest(Path.cwd())
        print("Source:",path,"Players:",len(rows))
        print(next((r for r in rows if r["player_id"]=="3277"),"Muheim not found"))
