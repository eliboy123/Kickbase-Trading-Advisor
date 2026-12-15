"""Read-only live diagnostic; run from the advisor working directory."""
import os
import sys
from datetime import datetime, timezone
from dotenv import load_dotenv
from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.user import login
from features.ligainsider_html import collect_html, id_text, schedule_fixtures

def main():
    load_dotenv()
    if os.getenv("LIGAINSIDER_HTML") != "1":
        print("LigaInsider is disabled.")
        return 2
    user,password=os.getenv("KICK_USER"),os.getenv("KICK_PASS")
    if not user or not password:
        print("Kickbase credentials unavailable (not printing credentials).")
        return 2
    token=login(user,password)
    def get(path):
        return get_json_with_token(BASE_URL+path,token)
    competition=1
    now=datetime.now(timezone.utc)
    table=get(f"/competitions/{competition}/table")
    names={id_text(t["tid"]):t["tn"] for t in table.get("it",[]) if t.get("tid") and t.get("tn")}
    schedule=get(f"/competitions/{competition}/matchdays")
    if len(sys.argv)>1:
        day=int(sys.argv[1])
    else:
        days=sorted({int(m["day"]) for g in schedule.get("it",[]) for m in g.get("it",[]) if "day" in m})
        day=next((d for d in days if len(schedule_fixtures(schedule,d,now))==9),None)
    if day is None:
        print("No complete future matchday found.")
        return 2
    observations=collect_html(day,now,[],names,get,competition)
    print(f"LIVE CHECK: ST {day}, clubs={len({r['team'] for r in observations.values()})}/{len(names)}, players={len(observations)}")
    from collections import Counter
    print("Status counts:", dict(Counter(r["status"] for r in observations.values())))
    for pid in ("2897","2068","11886","2863","118","173","7269","1671"):
        row=observations.get(pid)
        print(f"Player {pid}: {row['status'] if row else 'not matched'}")
    return 0 if observations else 3

if __name__=="__main__":
    sys.exit(main())
