import unittest
from datetime import datetime, timezone
import pandas as pd
from features.final_advisor import robust_recent_points

class RobustPointsTests(unittest.TestCase):
    def calculate(self, points, minutes=None, blowouts=()):
        dates=pd.date_range("2026-09-01",periods=len(points),freq="7D",tz="UTC")
        frame=pd.DataFrame({"md":dates,"p":points,"mp":minutes or [90]*len(points)})
        matches=[dict(finished=True,home="1",away="2",date=d.to_pydatetime(),
                      hg=8 if i in blowouts else 1,ag=1)
                 for i,d in enumerate(dates)]
        return robust_recent_points({"7":frame},"7",
                 datetime(2026,12,16,tzinfo=timezone.utc),"2026","1",matches)

    def test_ayhan_blowout(self):
        avg,n,flags=self.calculate([250,59,22,26,57,127],blowouts=(0,))
        self.assertEqual((avg,n),(58.2,5))
        self.assertTrue(any("margin" in f for f in flags))

    def test_short_appearance_not_diagnosed(self):
        avg,n,flags=self.calculate([60,60,60,60,60,-40],[90,90,90,90,90,10])
        self.assertEqual((avg,n),(60.0,5))
        self.assertTrue(any("cause unknown" in f for f in flags))

    def test_small_sample(self):
        self.assertIsNone(self.calculate([60,100])[0])

    def test_ordinary_bad_game_retained(self):
        self.assertEqual(self.calculate([50,55,60,40,-10])[0],39.0)

    def test_extreme_scores_symmetric(self):
        self.assertEqual(self.calculate([50,50,50,50,500])[0],65.0)
        self.assertEqual(self.calculate([50,50,50,50,-500])[0],35.0)

if __name__=="__main__":
    unittest.main()
