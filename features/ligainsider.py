"""Optional, private LigaInsider observations; no scraping or account access.

Input is a locally supplied JSON file from an authorized data source.
Never infer fitness from absence of a player in the source.
"""
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse

def load_observations(day, now):
    path = os.getenv("LIGAINSIDER_DATA_FILE")
    if not path:
        print("LigaInsider: no data file configured; baseline unchanged.")
        return {}
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError("expected list")
        records = {}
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
                if status not in ("starter", "bench", "out", "doubtful", "unknown"):
                    continue
                if pid not in records or stamp > records[pid][0]:
                    records[pid] = (stamp, dict(status=status, source_url=item["source_url"],
                                               observed_at=stamp.isoformat(), matchday=int(day),
                                               team=str(item["team"])))
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                continue
        print(f"LigaInsider: {len(records)} current observations for ST {day}.")
        return {pid: val[1] for pid, val in records.items()}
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
    if status == "bench":
        return availability, min(rotation, .65)
    if status == "starter" and availability == 1.0:
        return availability, max(rotation, .95)
    return availability, rotation
