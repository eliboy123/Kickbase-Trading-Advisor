import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from features.ligainsider import load_observations, apply_observation

class LigaInsiderTests(unittest.TestCase):
    def test_factors(self):
        self.assertEqual(apply_observation(1,.7,{"status":"starter"}),(1,.95))
        self.assertEqual(apply_observation(0,.7,{"status":"starter"}),(0,.7))
        self.assertEqual(apply_observation(1,1,{"status":"bench"}),(1,.65))
        self.assertEqual(apply_observation(1,1,{"status":"out"}),(0,1))
        self.assertEqual(apply_observation(1,1,None),(1,1))

    def test_freshness_and_matchday(self):
        now=datetime(2026,12,14,22,tzinfo=timezone.utc)
        record=dict(player_id=2897,team="Leipzig",matchday=14,status="starter",
                    observed_at=now.isoformat(),source_url="https://www.ligainsider.de/rocco-reitz_24546/")
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"data.json"
            path.write_text(json.dumps([record,dict(record,player_id=2,matchday=13),
                dict(record,player_id=3,observed_at=(now-timedelta(hours=7)).isoformat())]))
            with patch.dict(os.environ,{"LIGAINSIDER_DATA_FILE":str(path)}):
                self.assertEqual(set(load_observations(14,now)),{"2897"})
                path.write_text("invalid")
                self.assertEqual(load_observations(14,now),{})

if __name__=="__main__":
    unittest.main()
