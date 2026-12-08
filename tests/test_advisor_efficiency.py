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
        payload = {"it":[{"i":"1","mv":200},{"i":"2","ln":"Two","pos":4,"mv":300}]}
        with patch.object(opponents,"get_username",return_value="Me"), patch.object(opponents,"get_managers",return_value=[("Me","a"),("Other","b")]), patch.object(opponents,"get_json_with_token",return_value=payload):
            roster, coverage = opponents.opponent_inventory("mock","league",predictions,starts,points)
        self.assertEqual(len(roster),2)
        self.assertEqual(coverage.iloc[0]["status"],"OK")
        self.assertEqual(roster.loc[roster.player_id=="1","mv"].iloc[0],200)
        self.assertTrue(roster.loc[roster.player_id=="2","predicted_mv_target"].isna().all())
        self.assertTrue(roster["availability_status"].eq("Unbekannt").all())

if __name__ == "__main__":
    unittest.main()
