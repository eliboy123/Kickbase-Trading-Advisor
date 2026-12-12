"""Offline tests of the next-three-opponent scores. No network."""
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from features.predictions import fixture_scores as f

NOW=datetime(2026,12,9,tzinfo=timezone.utc)

def match(i,days,home,away,st=0,hg=None,ag=None):
    return {"mi":str(i),"day":i,"dt":(NOW+timedelta(days=days)).isoformat(),
            "t1":home,"t2":away,"st":st,"t1g":hg,"t2g":ag}

class FixtureTests(unittest.TestCase):
    def test_weight_combinations(self):
        self.assertEqual(len(f.VARIANTS),51)
        self.assertIn(f.STANDARD,f.VARIANTS)
        for w in f.VARIANTS:
            self.assertEqual(sum(w),100)
            self.assertTrue(all(lo<=x<=hi for x,(lo,hi) in zip(w,f.RANGES)))

    def test_three_fixture_standard_and_sensitivity(self):
        matrix=[[80,70,75,70,85],[30,50,35,80,45],[90,65,85,75,90]]
        score,variants,complete=f.summarize_scores(matrix)
        expected=sum(w*s/100 for w,s in zip(f.FIXTURE_WEIGHTS,
                     [sum(x*y/100 for x,y in zip(row,f.STANDARD)) for row in matrix]))
        self.assertAlmostEqual(score,expected)
        self.assertTrue(complete)
        self.assertLessEqual(min(variants),score)
        self.assertGreaterEqual(max(variants),score)

    def test_partial_not_ranked(self):
        score,variants,complete=f.summarize_scores([[80,None,70,None,90]]*3)
        self.assertFalse(complete)
        self.assertAlmostEqual(score,(30*80+20*70+15*90)/65)
        self.assertEqual(f.summarize_scores([[80]*5]*2),(None,[],False))

    def test_match_order_and_form(self):
        matches=f.parse_matches({"it":[{"it":[
            match(4,8,"1","2"),match(1,-8,"1","2",2,3,0),
            match(3,3,"2","1"),match(2,1,"1","2"),
            match(5,20,"2","1"),match(6,-1,"2","1",2,2,2)]}]})
        self.assertEqual([m["id"] for m in f.next_matches(matches,"1",NOW)],["2","3","4"])
        self.assertEqual(f.form_data(matches,"1",NOW),(4,2))
        fw,_,_=f.position_score(matches,"1",4,NOW)
        defender,_,_=f.position_score(matches,"1",2,NOW)
        self.assertAlmostEqual(fw,100/3)
        self.assertAlmostEqual(defender,100/6)

    def test_injury_and_unknown_status(self):
        self.assertEqual(f.injury_score({"it":[{"st":0,"ap":100},{"st":2,"ap":100}]}),
                         (100,2,2,.25))
        self.assertIsNone(f.injury_score({"it":[{"st":0},{"st":None}]})[0])

    def test_espn_window_crosses_years_and_deduplicates(self):
        lo = datetime(2026, 12, 29, tzinfo=timezone.utc)
        hi = datetime(2027, 1, 10, tzinfo=timezone.utc)
        inside = ("one", lo + timedelta(days=1), [])
        outside = ("old", lo - timedelta(days=2), [])
        newer = ("two", hi, [])
        with patch.object(f, "espn_events", side_effect=[[outside, inside], [inside, newer]]) as api:
            self.assertEqual(f.espn_window("ger.1", lo, hi), [inside, newer])
        self.assertEqual([c.args[1] for c in api.call_args_list], ["2026", "2027"])

    def test_espn_window_falls_back_to_month_and_day(self):
        lo = datetime(2026, 12, 9, tzinfo=timezone.utc)
        hi = lo + timedelta(days=1)
        event = ("one", lo, [])
        def fake(league, dates):
            if len(dates) < 8:
                raise f.ESPNTruncated("test")
            return [event] if dates == "20261209" else []
        with patch.object(f, "espn_events", side_effect=fake) as api:
            self.assertEqual(f.espn_window("ger.1", lo, hi), [event])
        self.assertEqual([c.args[1] for c in api.call_args_list],
                         ["2026", "202612", "20261208", "20261209", "20261210", "20261211"])

    def test_espn_window_does_not_hide_unavailable_source(self):
        import requests
        response = requests.Response()
        response.status_code = 403
        with patch.object(f, "espn_events", side_effect=requests.HTTPError("blocked", response=response)) as api:
            with self.assertRaises(requests.HTTPError):
                f.espn_window("ger.1", NOW, NOW + timedelta(days=1))
        self.assertEqual(api.call_count, 1)

    def test_workload_source_failure_not_zero(self):
        kickoff=NOW+timedelta(days=3)
        self.assertEqual(f.workload([], "1", kickoff, {"1":"a"},[],["unavailable"]),(None,0,None))
        extra=[("uefa.champions","x",NOW,{"a","b"})]
        score,league,cup=f.workload([],"1",kickoff,{"1":"a"},extra,[])
        self.assertAlmostEqual(score,100/3)
        self.assertEqual((league,cup),(0,1))

    def test_report_for_relevant_players_only(self):
        table={"it":[{"tid":"1","tn":"Bayern","cpl":1},{"tid":"2","tn":"Mainz","cpl":2}]}
        matches={"it":[{"it":[match(i,-i,"1","2",2,3,1) for i in range(1,6)]
                    +[match(i,7*(i-5),"1","2") for i in range(6,9)]}]}
        def get(url,token):
            if url.endswith("/table"):return table
            if url.endswith("/matchdays"):return matches
            if url.endswith("/teamprofile"):return {"it":[{"st":0,"ap":100}]}
            if url.endswith("/players/11"):return {"tid":"1","pos":4,"ln":"A"}
            if url.endswith("/players/22"):return {"tid":"1","pos":2,"ln":"B"}
            raise AssertionError(url)
        with patch.object(f,"get_json_with_token",side_effect=get),patch.object(f,"external_schedule",return_value=({"1":"a","2":"b"},[],[])):
            detail,summary=f.report("mock",{"11","22"},NOW)
        self.assertEqual(len(detail),6)
        # Player position and positional matchup score must coexist.
        self.assertEqual(set(detail["position"]), {2,4})
        self.assertIn("position_score", detail.columns)
        self.assertTrue(detail["position_score"].between(0,100).all())
        self.assertEqual(set(summary.player_id),{"11","22"})
        self.assertTrue(summary.full_criteria.all())
        self.assertNotEqual(summary.iloc[0].fixture_standard,summary.iloc[1].fixture_standard)

    def test_player_score_weights_and_range(self):
        import pandas as pd
        summary=pd.DataFrame([{"player_id":"1","player":"A","team":"T","position":3,
            "fixture_standard":60,"fixture_min":50,"fixture_mean":60,"fixture_max":70,"full_criteria":True}])
        points=pd.DataFrame([{"player_id":"1","last5_avg_points":999,"last5_weighted_avg":150,"season_avg_points":150}])
        starts=pd.DataFrame([{"player_id":"1","start_11_est_pct":100}])
        predictions=pd.DataFrame([{"player_id":"1","predicted_mv_target":300000}])
        scores=f.player_scores(summary,pd.DataFrame(),pd.DataFrame(),pd.DataFrame(),points,starts,predictions,{"1":10000000})
        self.assertAlmostEqual(scores.iloc[0].player_standard,92)
        self.assertAlmostEqual(scores.iloc[0].player_min,90)
        self.assertAlmostEqual(scores.iloc[0].player_max,94)

if __name__=="__main__":
    unittest.main()
