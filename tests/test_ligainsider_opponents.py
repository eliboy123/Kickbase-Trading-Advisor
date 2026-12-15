import contextlib
import io
import json
import sqlite3
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import pandas as pd
from features.final_advisor import run_final
from features.ligainsider_opponents import report_opponents, clear_context, register_context

class OpponentForecastTests(unittest.TestCase):
    def tearDown(self):
        clear_context()

    def test_actual_scorer_end_to_end_and_no_extra_api(self):
        now=datetime(2026,12,15,1,tzinfo=timezone.utc)
        kickoff=now+timedelta(days=3)
        own=dict(player_id="1",last_name="Own",team_name="Bayern",position=2,mv=10_000_000,last5_avg_points=100,availability_status="Kein Ausfall gemeldet")
        base=dict(own,manager="Other",lineup_slot=None,last5_weighted_avg=100,start_11_est_pct=100)
        frame=pd.DataFrame([dict(base,player_id="2",last_name="Starter"),dict(base,player_id="3",last_name="Omitted",lineup_slot=0),dict(base,player_id="4",last_name="Unknown"),dict(base,player_id="5",last_name="WrongTeam"),dict(base,player_id="6",last_name="Injured",availability_status="Verletzt")])
        coverage=pd.DataFrame([dict(manager="Other",status="OK",roster_count=5)])
        observations={str(i):dict(team="Bayern",status=s,competition_count=0,matchday=14) for i,s in [(1,"starter"),(2,"starter"),(3,"not_listed"),(6,"starter")]}
        observations["5"]=dict(team="Dortmund",status="starter",matchday=14)
        calls=[]
        def get(path):
            calls.append(path)
            if path=="/leagues/L/me/budget":
                return {"b":0}
            raise AssertionError("Unexpected extra API call: "+path)
        with sqlite3.connect(":memory:") as conn:
            conn.execute("CREATE TABLE point_forecasts (league TEXT,season TEXT,manager TEXT,day INTEGER,captured TEXT,selected INTEGER,baseline REAL,expected REAL)")
            with patch("features.final_advisor.collect_html",return_value=observations),patch("features.final_advisor.load_observations",return_value={}),contextlib.redirect_stdout(io.StringIO()) as out:
                run_final(conn,("L","2026","M"),[],get,now.isoformat(),[dict(day=14,date=kickoff,home="1",away="2",finished=False)],{"1":"Bayern","2":"Dortmund"},{},{},14,kickoff,pd.DataFrame([own]),pd.DataFrame([dict(base,player_id="2")]),pd.DataFrame([own]),1)
                result=report_opponents(frame,coverage)
                self.assertEqual(report_opponents(frame,coverage),[])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM final_player_forecasts").fetchone()[0],2)
            payload=json.loads(conn.execute("SELECT payload FROM final_player_forecasts WHERE player_id='2'").fetchone()[0])
            self.assertEqual(calls,["/leagues/L/me/budget"])
            self.assertIn("LigaInsider opponents: 3/5 linked; 5/5 scored; 1/1 rosters verified; rejected=0",out.getvalue())
            self.assertIn("FINAL P2P OFF-MARKET WATCHLIST",out.getvalue())
            self.assertEqual(len(result),5)
            by_id={r["player_id"]:r for r in result}
            self.assertEqual(by_id["2"]["expected"],payload["expected"])
            self.assertTrue(by_id["2"]["on_market"])
            self.assertEqual(by_id["2"]["fantasy_selection"],"not_selected")
            self.assertEqual(by_id["3"]["expected"],65)
            self.assertEqual(by_id["3"]["fantasy_selection"],"selected")
            self.assertEqual(by_id["4"]["ligainsider_status"],"unknown")
            self.assertEqual(by_id["5"]["ligainsider_status"],"unknown")
            self.assertEqual(by_id["6"]["expected"],0)

    def test_duplicate_and_own_ids_not_scored(self):
        def fail(*args):
            raise AssertionError("invalid row scored")
        register_context(14,"now",fail,market_ids=set(),own_ids={"1"})
        base=dict(manager="Other",last_name="X",team_name="Bayern",position=2,mv=1,lineup_slot=None,last5_avg_points=1)
        frame=pd.DataFrame([dict(base,player_id=p) for p in ("1","2","2")])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(report_opponents(frame),[])
        self.assertIn("rejected=3",out.getvalue())
