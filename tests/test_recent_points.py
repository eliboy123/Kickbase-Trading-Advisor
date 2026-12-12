"""Offline regression tests for two distinct recent-point windows."""
import unittest
from datetime import datetime, timedelta, timezone
import pandas as pd
from features.predictions.recent_points import recent_point_averages

class RecentPointsTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 12, 17, tzinfo=timezone.utc)
        self.rows = []
        matches = []
        for i, (points, minutes) in enumerate([(100,90),(90,90),(98,90),(97,90),(0,0),(0,0),(207,25),(0,0),(0,0)]):
            date = self.now - timedelta(days=(8-i)*7, hours=2)
            matches.append(dict(mi=str(i), day=i+1, dt=date.isoformat(), t1="1", t2="2", st=2))
            self.rows.append(dict(player_id="42", team_id="1", md=date.date().isoformat(),
                                  date=date.date().isoformat(), p=points, mp=minutes))
        # Future fixture and carried-forward rows must not enter the calculation.
        future = self.now + timedelta(days=1)
        matches.append(dict(mi="future", dt=future.isoformat(), t1="1", t2="2", st=0))
        self.rows.append(dict(player_id="42", team_id="1", md=future.date().isoformat(), date=future.date().isoformat(), p=999, mp=90))
        self.schedule = {"it":[{"it":matches}]}

    def calculate(self, rows=None):
        return recent_point_averages(pd.DataFrame(self.rows if rows is None else rows), self.schedule, now=self.now).iloc[0]

    def test_windows_and_weight(self):
        # Four old appearances plus the latest short appearance.
        r = self.calculate()
        self.assertAlmostEqual(r.last5_appearances_avg, 118.4)
        self.assertAlmostEqual(r.last5_matchdays_avg, 41.4)
        self.assertAlmostEqual(r.last5_weighted_avg, 72.2)
        self.assertEqual(r.last5_matchdays_known, 5)

    def test_unknown_not_zero_and_confirmed_zero(self):
        rows = [dict(x) for x in self.rows]
        rows[7]["p"] = None
        self.assertAlmostEqual(self.calculate(rows).last5_matchdays_avg, 41.4)
        rows[7]["mp"] = None
        r = self.calculate(rows)
        self.assertTrue(pd.isna(r.last5_matchdays_avg))
        self.assertTrue(pd.isna(r.last5_weighted_avg))
        self.assertEqual(r.last5_matchdays_known, 4)

    def test_missing_fixture_row_does_not_skip_back(self):
        r = self.calculate(self.rows[:7] + self.rows[8:])
        self.assertTrue(pd.isna(r.last5_matchdays_avg))
        self.assertEqual(r.last5_matchdays_target, 5)
        self.assertEqual(r.last5_matchdays_known, 4)

    def test_negative_points_and_duplicate(self):
        rows = [dict(x) for x in self.rows]
        rows[6]["p"] = -10
        r = self.calculate(rows + [dict(rows[6])])
        self.assertAlmostEqual(r.last5_matchdays_avg, -2)
        self.assertAlmostEqual(r.last5_appearances_avg, 75)
        self.assertAlmostEqual(r.last5_weighted_avg, 28.8)

    def test_no_verified_schedule(self):
        r = recent_point_averages(pd.DataFrame(self.rows), None, now=self.now).iloc[0]
        self.assertTrue(pd.isna(r.last5_weighted_avg))

if __name__ == "__main__":
    unittest.main()
