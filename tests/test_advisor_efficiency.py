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

if __name__ == "__main__":
    unittest.main()
