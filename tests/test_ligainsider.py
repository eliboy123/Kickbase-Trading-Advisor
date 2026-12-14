import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from features.ligainsider import load_observations, apply_observation, refresh_feed
from features.ligainsider_html import parse_lineup, match_players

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

    def test_conflicting_observations(self):
        now=datetime(2026,12,14,22,tzinfo=timezone.utc)
        record=dict(player_id=2897,team="Leipzig",matchday=14,status="starter",
                    observed_at=now.isoformat(),source_url="https://www.ligainsider.de/rocco-reitz_24546/")
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"data.json"
            path.write_text(json.dumps([record,dict(record,status="out")]))
            with patch.dict(os.environ,{"LIGAINSIDER_DATA_FILE":str(path)}):
                self.assertEqual(load_observations(14,now),{})

    def test_remote_feed_and_cache(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"cache.json"
            with patch.dict(os.environ,{"LIGAINSIDER_FEED_URL":"https://example.com/feed",
                                        "LIGAINSIDER_CACHE_FILE":str(path)}):
                with patch("features.ligainsider.requests.get") as request:
                    response=request.return_value.__enter__.return_value
                    response.status_code=200
                    response.iter_content.return_value=[b"[]"]
                    self.assertEqual(refresh_feed(),str(path))
                    self.assertEqual(refresh_feed(),str(path))
                    request.assert_called_once()
                    self.assertFalse(request.call_args.kwargs["allow_redirects"])

class HTMLTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,14,22,tzinfo=timezone.utc)
        self.kickoff=datetime(2026,12,19,17,30,tzinfo=timezone.utc)
        cells=[]
        for i in range(11):
            links=f'<a href="/player-{i}_{i+100}/">Player {i}</a>'
            if i==3:
                links+='<a href="/other-player_999/">Other Player</a>'
            cells.append('<div class="player_position_column">'+links+'</div>')
        self.html=('<h1>Voraussichtliche Aufstellung</h1><h2>RB Leipzig</h2>'
                   '<div>Heimspiel Sa. 19.12.2026 | 18:30 gegen Borussia Dortmund</div>'
                   '<div class="player_position_row">'+''.join(cells)+'</div>'
                   '<div>Letzte Aktualisierung: Heute | 14.12.2026 15:39</div>'
                   '<h2>KADER</h2>')
    def parse(self,html=None,opponent="Dortmund",kickoff=None):
        return parse_lineup(html or self.html,"Leipzig",opponent,kickoff or self.kickoff,self.now)
    def test_positions(self):
        rows=self.parse()
        self.assertEqual(len(rows),12)
        self.assertEqual(sum(r["status"]=="starter" for r in rows),10)
        self.assertEqual(sum(r["status"]=="alternative" for r in rows),2)
        self.assertEqual(apply_observation(1,1,{"status":"alternative"}),(1,.9))
    def test_reject_wrong_fixture_and_topelf(self):
        self.assertEqual(self.parse(opponent="Bayern"),[])
        self.assertEqual(self.parse(kickoff=self.kickoff+timedelta(days=1)),[])
        self.assertEqual(self.parse(self.html.replace("Voraussichtliche Aufstellung","Topelf 2026/27")),[])
        self.assertEqual(self.parse(self.html.replace("14.12.2026 15:39","01.12.2026 15:39")),[])
        self.assertEqual(self.parse(self.html.replace("player_position_column","unknown")),[])
    def test_unique_match(self):
        rows=self.parse()
        roster=[{"i":123,"fn":"Player","ln":"0"},{"i":124,"fn":"Player","ln":"1"}]
        self.assertEqual(set(match_players(rows,roster)),{"123","124"})
        self.assertEqual(set(match_players(rows,roster+[{"i":125,"fn":"Player","ln":"0"}])),{"124"})

if __name__=="__main__":
    unittest.main()
