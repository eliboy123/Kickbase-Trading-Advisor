"""Offline regression tests; never call the real Kickbase API."""
import tempfile
import unittest
from unittest.mock import patch, Mock
from pathlib import Path
import os
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from kickbase_api import config
from features.predictions import data_handler

class RequestTests(unittest.TestCase):
    def setUp(self):
        config._cache.clear()
        config._next = 0
        config._blocked = False
        config._waited = 0
        config._cache_enabled = False

    def tearDown(self):
        config._cache.clear()
        config._cache_enabled = False
        config._blocked = False

    @patch("kickbase_api.config.time.sleep")
    @patch("kickbase_api.config.requests.get")
    def test_analysis_reuses_success_and_copies_payload(self, get, sleep):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = {"it": [1]}
        config.enable_analysis_cache()
        first = config.get_json_with_token("https://example.invalid/x", "mock")
        first["it"].append(2)
        second = config.get_json_with_token("https://example.invalid/x", "mock")
        self.assertEqual(second, {"it":[1]})
        self.assertEqual(get.call_count, 1)
        config.get_json_with_token("https://example.invalid/x", "different-token")
        self.assertEqual(get.call_count, 2)

    @patch("kickbase_api.config.time.sleep")
    @patch("kickbase_api.config.requests.get")
    def test_long_retry_after_stops_further_gets(self, get, sleep):
        get.return_value = Mock(status_code=429, headers={"Retry-After":"600"})
        for url in ("https://example.invalid/a", "https://example.invalid/b"):
            with self.assertRaises(RuntimeError):
                config.get_json_with_token(url, "mock")
        self.assertEqual(get.call_count, 1)

class HistoricalCacheTests(unittest.TestCase):
    def test_current_date_and_force_refresh(self):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                now = datetime.now(ZoneInfo("Europe/Berlin"))
                expected = now.date() if (now.hour, now.minute) >= (22,15) else now.date()-timedelta(days=1)
                with sqlite3.connect("player_data_total.db") as con:
                    con.execute("CREATE TABLE player_data_1d (player_id INTEGER, date TEXT, mv REAL)")
                    con.executemany("INSERT INTO player_data_1d VALUES (?, ?, ?)",
                                    [(i, str(expected), 500000) for i in range(100)])
                with patch.dict(os.environ, {"KICK_FORCE_RELOAD":"0"}):
                    self.assertFalse(data_handler.check_if_data_reload_needed())
                with patch.dict(os.environ, {"KICK_FORCE_RELOAD":"1"}):
                    self.assertTrue(data_handler.check_if_data_reload_needed())
            finally:
                os.chdir(old)

class OpponentTests(unittest.TestCase):
    def test_inventory_preserves_unpredicted_player_and_missing_status(self):
        import pandas as pd
        from features.predictions import opponents
        predictions = pd.DataFrame([dict(player_id="1", last_name="One", team_name="T",
            position=2, mv=100, date="2026-12-01", mv_change_1d=1, predicted_mv_target=2)])
        starts = pd.DataFrame([dict(player_id="1", start_11_est_pct=80, observed_games=5)])
        points = pd.DataFrame([dict(player_id="1", season_avg_points=90, last5_avg_points=100, last5_games_recorded=5)])
        payload = {"u":"b","nps":2,"it":[{"pi":"1","pn":"One","mv":200},{"pi":"2","pn":"Two","pos":4,"mv":300}]}
        with patch.object(opponents,"get_username",return_value="Me"), patch.object(opponents,"get_managers",return_value=[("Me","a"),("Other","b")]), patch.object(opponents,"get_json_with_token",return_value=payload), patch("kickbase_api.user.get_players_in_squad",return_value={"it":[{"i":"99"}]}):
            roster, coverage = opponents.opponent_inventory("mock","league",predictions,starts,points)
        self.assertEqual(len(roster),2)
        self.assertEqual(coverage.iloc[0]["status"],"OK")
        self.assertEqual(roster.loc[roster.player_id=="1","mv"].iloc[0],200)
        self.assertTrue(roster.loc[roster.player_id=="2","predicted_mv_target"].isna().all())
        self.assertTrue(roster["availability_status"].eq("Unbekannt").all())

    def test_documented_count_mismatch_rejected(self):
        from features.predictions.opponents import parse_squad
        with self.assertRaises(ValueError):
            parse_squad({"nps":2,"it":[{"pi":"1","pn":"One","mv":200}]})

    def test_squad_fields(self):
        from features.predictions.opponents import parse_squad
        record = parse_squad({"u":"7","nps":1,"it":[{"pi":"123","pn":"Player",
            "pos":3,"mv":7000000,"lo":0,"p":300,"ap":100}]})[0]
        self.assertEqual(record["player_id"],"123")
        self.assertEqual(record["live_name"],"Player")
        self.assertEqual(record["lineup_slot"],0)
        self.assertEqual(record["api_avg_points"],100)

class TargetedTests(unittest.TestCase):
    def test_scope_and_current_history_no_reload(self):
        import pandas as pd
        from features.predictions import targeted
        ids = targeted.relevant_ids([{"i":"1"}], [{"i":"1"},{"i":"3"}],
                                    [{"player_id":"2"}])
        self.assertEqual(ids, {"1","2","3"})
        day = str(targeted.market_date())
        old = pd.DataFrame([dict(player_id="1",date=day,md=day,mv=200,p=100),
                            dict(player_id="999",date=day,md=day,mv=300,p=100)])
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp)/"test.db")
            old.to_sql("player_data_1d", sqlite3.connect(db), index=False)
            with sqlite3.connect(db) as con:
                con.execute("CREATE TABLE league_refresh_meta (player_id TEXT PRIMARY KEY, match_marker TEXT, market_checked TEXT)")
                con.execute("INSERT INTO league_refresh_meta VALUES (?,?,?)",("1","none",day))
            def fake_get(url, token):
                if url.endswith("/matchdays"):
                    return {"it":[]}
                self.assertTrue(url.endswith("/players/1"), url)
                return {"mv":200,"tid":"1"}
            with patch.object(targeted,"DB",db), patch.object(targeted,"get_json_with_token",side_effect=fake_get), patch.object(targeted,"get_player_market_value") as mv, patch.object(targeted,"get_player_performance") as perf:
                combined, valid, live = targeted.refresh_relevant("mock", {"1"}, old)
                mv.assert_not_called()
                perf.assert_not_called()
            self.assertEqual(valid,{"1"})
            self.assertEqual(live,{"1":200})
            self.assertEqual(set(combined.player_id),{"1","999"})

    def test_new_player_updates_only_selected_ids_and_preserves_old_training_rows(self):
        import pandas as pd
        from features.predictions import targeted
        day = targeted.market_date()
        earlier = day-timedelta(days=1)
        old = pd.DataFrame([dict(player_id="999",date=str(earlier),md=str(earlier),
            mv=300,p=100,team_id="1",t1="1",t2="2",position=3,team_name="Club",
            first_name="Old",last_name="Player",mp=90,ppm=1.1,t1g=1,t2g=0,won=1,k=None,competition_id=1)])
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp)/"test.db")
            with sqlite3.connect(db) as con:
                old.to_sql("player_data_1d",con,index=False)
            def fake_get(url, token):
                if url.endswith("/matchdays"):
                    return {"it":[]}
                self.assertTrue(url.endswith("/players/2"))
                return {"i":"2","tid":"1","tn":"Club","fn":"New","ln":"Player","pos":3,"mv":400}
            market = [{"date":str(earlier),"mv":300},{"date":str(day),"mv":400}]
            perf = [{"date":str(earlier),"md":str(earlier),"p":90,"mp":90,
                     "ppm":1,"t1":"1","t2":"2","t1g":1,"t2g":0,"won":1,"k":[]}]
            with patch.object(targeted,"DB",db), patch.object(targeted,"get_json_with_token",side_effect=fake_get), patch.object(targeted,"get_player_market_value",return_value=market), patch.object(targeted,"get_player_performance",return_value=perf):
                combined, valid, live = targeted.refresh_relevant("mock", {"2"}, old)
            self.assertEqual(valid,{"2"})
            self.assertEqual(set(combined.player_id),{"2","999"})
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM player_data_1d WHERE player_id='999'").fetchone()[0],1)

if __name__ == "__main__":
    unittest.main()
