import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from local_ui import modern_dashboard as ui
from scripts.install_modern_dashboard import install

STAMP="2026-12-15T01:10:09.184924+00:00"

def player(i,name,**kw):
    d=dict(player_id=str(i),name=name,group="squad",position=3,expected=80,baseline_expected=100,ligainsider_delta=-20,
           mv=10_000_000,daily_mv_change=100_000,points_per_million=8,risk=40,source="last5",selected=True,
           availability=1,rotation=.8,ligainsider={"team":"Frankfurt","status":"starter","competition_count":0})
    d.update(kw)
    return d

def opponent(i,name,**kw):
    d=player(i,name,group="opponent",manager="Manager A",club="Frankfurt",fantasy_selection="not_selected",
             roster_verified=True,on_market=False,ligainsider_status="starter",competition_count=0,
             availability_status="Kein Ausfall gemeldet",lineup_slot=None,matchday=14,captured=STAMP)
    d.update(kw)
    return d

def fake_data():
    own=[player(1,"Test TW",position=1)]+[player(i,"Spieler "+str(i),position=2 if i<=5 else 3 if i<=10 else 4) for i in range(2,12)]
    market=[player(20,"Market Test",group="market",listing_price=11_000_000,points_per_asking_million=7.27)]
    plan=dict(players=[p["name"] for p in own],sell=[],points=880,risk=100,conflicts=0,cash_if_all_bench_sold=5_000_000)
    return dict(decision=dict(expected=880,budget=-6_000_000,model="raw",band=[700,900],plans={"deadline_budget":plan}),
                day=14,captured=STAMP,players=own+market,details=[],history=[(13,800,760)],observed=(0,None,None),prospective=[])

def fake_log(rows=None):
    rows=rows if rows is not None else [opponent(30,"Wolf",expected=90),opponent(31,"Moore",expected=100),opponent(32,"Tella",ligainsider_status="not_listed",mv=8_000_000),opponent(33,"Market Test",on_market=True,expected=110)]
    return ("LigaInsider input: ST 14, 18 clubs, 9 verified upcoming fixtures, asof="+STAMP+"\n"
            "=== LEAGUE STANDINGS ===\n         manager  season_points\n       Manager A           9000\n"
            "=== Manager Budgets ===\n0 Manager A  20.000.000  100.000.000  -30.000.000  50.000.000\n"
            "=== MY OPEN BIDS ===\nIdentified open bids: 1\n  player_id last_name  team_name        mv  listing_price   own_bid  hours_to_exp  predicted_mv_target\n0      20    Market Test  Frankfurt  10422214       10249334  11842845           NaN              145.758\nTotal known bid amount: 11,842,845 EUR\n"
            "=== MY PLAYERS ON TRANSFER MARKET ===\nIdentified own listings: 0\nTotal known asking prices (not guaranteed proceeds): 0 EUR\n"
            "Known realized P&L: 13,747,588 EUR\nKnown unrealized P&L: -4,385,524 EUR\n"
            "=== LIGAINSIDER OPPONENT CONTEXT ===\n"+"\n".join(json.dumps(r) for r in rows)+"\n"
            f"LigaInsider opponents: {len(rows)}/{len(rows)} linked; {len(rows)}/{len(rows)} scored; 1/1 rosters verified; rejected=0\n"
            "=== FINAL OPPONENT PLAYER POINTS ===\nAPI statistics: GET attempts=210, runtime=34.7s\n\nExit-Code: 0\n")

def fixture_html(root):
    root=Path(root)
    (root/"runs").mkdir(exist_ok=True)
    (root/"runs"/"Run_000091.txt").write_text(fake_log())
    dashboard=ui.render(root,lambda r:fake_data())
    return '<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>body{max-width:950px;margin:auto;padding:20px}section{border:1px solid #444;margin:15px 0;padding:15px}.metrics{display:grid}.scroll{overflow:auto}table{width:100%;white-space:nowrap}th,td{text-align:right}th:first-child,td:first-child{text-align:left}'+ui.CSS+'</style></head><body><h1>Kickbase Advisor</h1><p>Bereit</p><section id="analysis"><h2>Analyse</h2><form action="/action" method="post"><input type="hidden" name="csrf" value="TOKEN"><button name="mode" value="auto">Normale Analyse starten</button></form></section>'+dashboard+'<section><h2>Manuelles Gebot</h2><form action="/action" method="post"><input type="hidden" name="csrf" value="TOKEN"><input name="player"><input name="amount"><button name="action" value="preview">Vorschau</button><button name="action" value="bid">Bieten</button></form></section><section><h2>ChatGPT-Auswertung</h2><p>Auswertung</p></section><section id="history"><h2>Run-Historie</h2>'+ui.render_logs(root/"runs")+'</section></body></html>'

class ModernDashboardTests(unittest.TestCase):
    def test_strict_snapshot_and_no_stale_opponents(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); (root/"runs").mkdir()
            good=root/"runs"/"good.txt"; good.write_text(fake_log())
            (root/"runs"/"bad.txt").write_text(fake_log().replace("Exit-Code: 0","Exit-Code: 1"))
            (root/"runs"/"old.txt").write_text(fake_log().replace(STAMP,"2026-12-14T01:10:09+00:00"))
            path,raw=ui.snapshot_log(root,STAMP,14)
            self.assertEqual(path,good)
            self.assertEqual(len(ui.parse_opponents(raw,STAMP,14)),4)
            self.assertEqual(ui.parse_opponents(raw,STAMP,15),[])
            self.assertEqual(ui.parse_opponents(fake_log([opponent(1,"a"),opponent(1,"b")]),STAMP,14),[])
            self.assertEqual(ui.totals(raw)["bid_total"],11842845)
            self.assertEqual(ui.bid_rows(raw,fake_data()["players"])[0][1],"Market Test")
            self.assertEqual(ui.budget_rows(raw)["Manager A"][3],50_000_000)
            self.assertEqual(ui.standings(raw),[("Manager A",9000)])
            self.assertFalse(ui.completed(raw.replace("Exit-Code: 0","REPORT INCOMPLETE\nExit-Code: 0")))
            self.assertEqual(ui.snapshot_log(root,STAMP,15),(None,""))

    def test_render_escaping_and_coverage(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); (root/"runs").mkdir()
            (root/"runs"/"Run.txt").write_text(fake_log([opponent(30,'<img src=x onerror=alert(1)>')]))
            result=ui.render(root,lambda r:fake_data())
            self.assertNotIn('<img src=x',result)
            self.assertIn('&lt;img src=x',result)
            self.assertIn('data-p2p="yes"',result)
            self.assertIn('data-player="30"',result)
            self.assertIn("11,84 Mio.",result)
            self.assertIn("Ohne LI",result)
            self.assertIn("Orientierender historischer Fehlerbereich",result)
            self.assertEqual(ui.manager_summary(ui.parse_opponents(fake_log(),STAMP,14),fake_log())[0][6],None)

    def test_installer_preserves_server_and_existing_dashboard(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); (root/"local_ui").mkdir()
            server=root/"local_ui/server.py"; server.write_text("CSS=''\nrender(ROOT)\nrender_logs(RUNS)\n")
            dash=root/"local_ui/dashboard.py"; original="CSS=''\ndef load_dashboard(root): pass\ndef render(root): return 'old'\ndef render_logs(runs): return 'old'\n"; dash.write_text(original)
            (root/"local_ui/modern_dashboard.py").write_text("CSS=''\n")
            before=server.read_bytes()
            install(root)
            first=dash.read_bytes()
            self.assertTrue(first.startswith(original.encode()))
            install(root)
            self.assertEqual(dash.read_bytes(),first)
            self.assertEqual(server.read_bytes(),before)
            self.assertEqual(len(list((root/".advisor-backups").glob("*/dashboard.py"))),1)

if __name__=="__main__":
    unittest.main()
