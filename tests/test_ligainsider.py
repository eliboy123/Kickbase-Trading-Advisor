import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from features.ligainsider import load_observations, apply_observation, refresh_feed
from features.ligainsider_html import parse_lineup, match_players, collect_html, schedule_fixtures, roster_names, not_listed_players, BERLIN

class LigaInsiderTests(unittest.TestCase):
    def test_factors(self):
        self.assertEqual(apply_observation(1,.7,{"status":"starter"}),(1,.95))
        self.assertEqual(apply_observation(0,.7,{"status":"starter"}),(0,.7))
        self.assertEqual(apply_observation(1,1,{"status":"bench"}),(1,.65))
        self.assertEqual(apply_observation(1,1,{"status":"out"}),(0,1))
        self.assertEqual(apply_observation(1,1,None),(1,1))

    def test_omission_and_competition_factors(self):
        self.assertEqual(apply_observation(1,1,{"status":"not_listed"}),(1,.65))
        self.assertEqual(apply_observation(0,1,{"status":"not_listed"}),(0,.65))
        self.assertEqual(apply_observation(1,.5,{"status":"not_listed"}),(1,.5))
        self.assertEqual(apply_observation(1,1,{"status":"alternative","competition_count":2}),(1,.8))
        self.assertEqual(apply_observation(1,.77,{"status":"alternative","competition_count":2}),(1,.77))
        self.assertEqual(apply_observation(1,1,{"status":"alternative","competition_count":3}),(1,.7))
        self.assertEqual(apply_observation(1,1,{"status":"unknown"}),(1,1))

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

    def test_omission_requires_complete_identity_coverage(self):
        rows=self.parse()
        roster=[{"i":123+i,"fn":"Player","ln":str(i)} for i in range(11)]
        roster += [{"i":200,"fn":"Other","ln":"Player"},{"i":201,"fn":"Unlisted","ln":"Example"}]
        matched=match_players(rows,roster)
        self.assertEqual(len(matched),len(rows))
        self.assertEqual(not_listed_players(rows,roster,matched),{"201"})
        self.assertEqual(not_listed_players(rows,roster[:-2]+roster[-1:],match_players(rows,roster[:-2]+roster[-1:])),set())
        self.assertEqual(not_listed_players(rows,roster+[{"i":202}],matched),set())
        self.assertEqual(not_listed_players(rows,roster+[{}],matched),set())
        self.assertEqual(not_listed_players(rows,roster+[roster[-1]],matched),set())

class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc).replace(second=0,microsecond=0)
        self.kickoff=self.now+timedelta(days=2)
        self.raw=dict(day="14",dt=self.kickoff.isoformat(),t1={"i":7},t2=8,st=0)
        self.schedule={"it":[{"it":[self.raw,dict(self.raw)]}]}
    def test_schedule_normalization(self):
        rows=schedule_fixtures(self.schedule,14,self.now)
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]["home"],rows[0]["away"]),("7","8"))
        self.assertEqual(schedule_fixtures({"it":[{"it":[dict(self.raw,st=2)]}]},14,self.now),[])
    def test_complete_pipeline_with_ids_only_roster(self):
        # Representative HTML and raw Kickbase responses, not a live site.
        date=self.kickoff.astimezone(BERLIN).strftime("%d.%m.%Y | %H:%M")
        updated=self.now.astimezone(BERLIN).strftime("%d.%m.%Y %H:%M")
        cells="".join(f'<div class="player_position_column"><a href="/player-{i}_{i+100}/">Player {i}</a></div>' for i in range(11))
        html=(f'<h1>Voraussichtliche Aufstellung</h1><h2>RB Leipzig</h2>'
              f'<div>{date} gegen Borussia Dortmund</div>'
              f'<div class="player_position_row">{cells}</div>'
              f'<div>Letzte Aktualisierung: {updated}</div><h2>KADER</h2>')
        def get(path):
            if path.endswith("/matchdays"):
                return self.schedule
            if path.endswith("/teams/7/teamprofile"):
                return {"it":[{"i":123}]}
            raise AssertionError(path)
        # One club is deliberately unmatched to prove partial coverage.
        with patch.dict(os.environ,{"LIGAINSIDER_HTML":"1"}), \
             patch("features.ligainsider_html.permitted"), \
             patch("features.ligainsider_html.cached_html",return_value=(html,self.now)), \
             patch("features.ligainsider_html.load_cached_names",return_value={("7","123"):{"fn":"Player","ln":"0"}}):
            rows=collect_html(14,self.now,[],{7:"Leipzig",8:"Dortmund"},get,1)
        self.assertEqual(set(rows),{"123"})
        self.assertEqual(rows["123"]["status"],"starter")
        self.assertEqual(rows["123"]["matchday"],14)

    def test_complete_pipeline_records_unlisted(self):
        date=self.kickoff.astimezone(BERLIN).strftime("%d.%m.%Y | %H:%M")
        updated=self.now.astimezone(BERLIN).strftime("%d.%m.%Y %H:%M")
        cells="".join(f'<div class="player_position_column"><a href="/player-{i}_{i+100}/">Player {i}</a></div>' for i in range(11))
        html=(f'<h1>Voraussichtliche Aufstellung</h1><h2>RB Leipzig</h2>'
              f'<div>{date} gegen Borussia Dortmund</div>'
              f'<div class="player_position_row">{cells}</div>'
              f'<div>Letzte Aktualisierung: {updated}</div><h2>KADER</h2>')
        def get(path):
            if path.endswith("/matchdays"):
                return self.schedule
            if path.endswith("/teams/7/teamprofile"):
                return {"it":[{"i":123+i,"fn":"Player","ln":str(i)} for i in range(11)]+[{"i":999,"ln":"Unlisted"}]}
            raise AssertionError(path)
        with patch.dict(os.environ,{"LIGAINSIDER_HTML":"1"}), \
             patch("features.ligainsider_html.permitted"), \
             patch("features.ligainsider_html.cached_html",return_value=(html,self.now)), \
             patch("features.ligainsider_html.load_cached_names",return_value={}):
            rows=collect_html(14,self.now,[],{7:"Leipzig",8:"Dortmund"},get,1)
        self.assertEqual(len(rows),12)
        self.assertEqual(rows["999"]["status"],"not_listed")
        self.assertEqual(rows["999"]["evidence"],"complete_lineup_and_current_club_roster")
        self.assertEqual(rows["123"]["status"],"starter")

if __name__=="__main__":
    unittest.main()
