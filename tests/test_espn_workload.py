import unittest
from datetime import datetime, timezone, timedelta
from features.espn_workload import collect_workload, canonical, parse_events

UTC=timezone.utc

class WorkloadTests(unittest.TestCase):
    def setUp(self):
        self.target=datetime(2026,12,12,14,30,tzinfo=UTC)
        self.now=self.target-timedelta(days=1)
        self.previous=self.target-timedelta(days=6)
        self.europe=self.target-timedelta(hours=65)
        self.names={"1":"Bayern","2":"Dortmund"}
        self.fixtures=[
            dict(day=12,date=self.previous,home="1",away="2",finished=True),
            dict(day=13,date=self.target,home="2",away="1",finished=False)]
        self.teams={"10":{canonical("Bayern Munich")},"20":{canonical("Borussia Dortmund")}}
    def fetch(self,league,day):
        rows=[]
        if league=="ger.1":
            rows=[dict(id="bl12",date=self.previous,teams=self.teams,state="completed"),
                  dict(id="bl13",date=self.target,teams=self.teams,state="scheduled")]
        if league=="uefa.champions":
            rows=[dict(id="cl1",date=self.europe,teams={"10":self.teams["10"],"99":{"other"}},state="completed")]
        return [r for r in rows if r["date"].date()==day]
    def test_completed_and_rest(self):
        result,errors=collect_workload(self.names,self.fixtures,13,self.now,self.fetch)
        self.assertFalse(errors)
        self.assertTrue(result["1"]["known"])
        self.assertEqual(result["1"]["played_7d"],2)
        self.assertEqual(result["1"]["extra_7d"],1)
        self.assertEqual(result["1"]["rest_hours"],65)
        self.assertEqual(result["2"]["rest_hours"],144)
    def test_missing_source_not_zero(self):
        def fail(league,day):
            if league=="uefa.europa":
                raise ValueError("unavailable")
            return self.fetch(league,day)
        result,errors=collect_workload(self.names,self.fixtures,13,self.now,fail)
        self.assertTrue(errors)
        self.assertFalse(result["1"]["known"])
        self.assertNotIn("played_7d",result["1"])
    def test_crosscheck(self):
        def missing(league,day):
            return [r for r in self.fetch(league,day) if r["id"]!="bl12"]
        result,_=collect_workload(self.names,self.fixtures,13,self.now,missing)
        self.assertFalse(result["1"]["known"])
    def test_truncation(self):
        with self.assertRaises(ValueError):
            parse_events({"count":2,"events":[]})
    def test_cancelled(self):
        self.assertEqual(parse_events({"events":[{"id":"1","competitions":[{"status":{"type":{"name":"STATUS_CANCELED"}}}]}]}),[])
if __name__=="__main__":
    unittest.main()
