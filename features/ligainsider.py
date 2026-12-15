"""Optional, private LigaInsider JSON observations; no account access.

Input is a locally supplied JSON file from an authorized data source.
Never infer fitness from absence of a player in the source.\nA not_listed observation describes lineup omission, not fitness.
"""
import json
import os
import tempfile
import time
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse

def refresh_feed():
    """Fetch an explicitly authorized normalized HTTPS feed at most every six hours."""
    url = os.getenv("LIGAINSIDER_FEED_URL")
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        print("LigaInsider: feed must use HTTPS without embedded credentials.")
        return None
    path = Path(os.getenv("LIGAINSIDER_CACHE_FILE", "data/ligainsider-feed.json"))
    try:
        if path.is_file() and 0 <= time.time()-path.stat().st_mtime < 21600:
            return str(path)
        headers = {"Accept":"application/json"}
        secret = os.getenv("LIGAINSIDER_FEED_TOKEN")
        if secret:
            headers["Authorization"] = "Bearer " + secret
        with requests.get(url, headers=headers, timeout=(5,15), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise ValueError("unexpected HTTP status")
            buf = bytearray()
            for chunk in response.iter_content(16384):
                buf.extend(chunk)
                if len(buf) > 2_000_000:
                    raise ValueError("oversized feed")
        payload = json.loads(buf)
        if not isinstance(payload, list):
            raise ValueError("expected list")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump(payload, f, ensure_ascii=False)
        try:
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return str(path)
    except (OSError, ValueError, requests.RequestException) as exc:
        print(f"LigaInsider feed unavailable ({type(exc).__name__}); checking cached observations.")
        return str(path) if path.is_file() else None

def load_observations(day, now):
    path = os.getenv("LIGAINSIDER_DATA_FILE") or refresh_feed()
    if not path:
        print("LigaInsider: no optional JSON feed configured.")
        return {}
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError("expected list")
        records = {}
        conflicts = set()
        for item in payload:
            try:
                if int(item["matchday"]) != int(day):
                    continue
                stamp = datetime.fromisoformat(item["observed_at"].replace("Z", "+00:00"))
                if stamp.tzinfo is None or not timedelta(0) <= now-stamp <= timedelta(hours=6):
                    continue
                url = urlparse(item["source_url"])
                if url.scheme != "https" or url.hostname not in ("www.ligainsider.de", "ligainsider.de"):
                    continue
                pid = str(int(item["player_id"]))
                status = item["status"]
                if status not in ("starter", "bench", "alternative", "not_listed", "out", "doubtful", "unknown"):
                    continue
                if pid in records and stamp == records[pid][0] and (status != records[pid][1]["status"] or str(item["team"]) != records[pid][1]["team"]):
                    conflicts.add((pid, stamp))
                if pid not in records or stamp > records[pid][0]:
                    records[pid] = (stamp, dict(status=status, source_url=item["source_url"],
                                               observed_at=stamp.isoformat(), matchday=int(day),
                                               team=str(item["team"]), competition_count=item.get("competition_count")))
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                continue
        print(f"LigaInsider: {len(records)} current observations for ST {day}.")
        return {pid: val[1] for pid, val in records.items() if (pid, val[0]) not in conflicts}
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        print(f"LigaInsider unavailable ({type(exc).__name__}); baseline unchanged.")
        return {}

def apply_observation(availability, rotation, observation):
    """Conservative experimental factors, not calibrated probabilities."""
    status = (observation or {}).get("status")
    if status == "out":
        return 0.0, rotation
    if status == "doubtful":
        return min(availability, .8), rotation
    if status == "alternative":
        count=(observation or {}).get("competition_count")
        cap={1:.90,2:.80,3:.70}.get(count,.90) if type(count) is int else .90
        return availability, min(rotation, cap)
    if status in ("bench", "not_listed"):
        return availability, min(rotation, .65)
    if status == "starter" and availability == 1.0:
        return availability, max(rotation, .95)
    return availability, rotation
