import requests
import time
import threading
import os
import atexit
import copy
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

BASE_URL = "https://api.kickbase.com/v4"
_lock = threading.RLock()
_cache = {}
_next = 0.0
_calls = 0
_hits = 0
_limits = 0
_blocked = False
_started = time.monotonic()
# Conservative default; not a claim about Kickbase's actual limit.
_interval = max(0.25, float(os.getenv("KICK_REQUEST_INTERVAL", "0.5")))
_cache_enabled = False

def get_json_with_token(url, token):
    """Serialize GETs, respect server cooldown and reuse analysis snapshots only."""
    global _next, _calls, _hits, _limits, _blocked
    key = (token, url)
    with _lock:
        if _cache_enabled and key in _cache:
            _hits += 1
            return copy.deepcopy(_cache[key])
        if _blocked:
            raise RuntimeError("Kickbase rate limit: further network requests stopped for this run")
        waited = 0
        for attempt in range(5):
            time.sleep(max(0, _next - time.monotonic()))
            _calls += 1
            try:
                resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=30)
            finally:
                _next = time.monotonic() + _interval
            if resp.status_code == 429:
                _limits += 1
                delay = min(60 * 2 ** attempt, 300)
                retry = resp.headers.get("Retry-After")
                if retry:
                    try:
                        delay = max(1, int(retry))
                    except ValueError:
                        try:
                            delay = max(1, (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds())
                        except (ValueError, TypeError, OverflowError):
                            pass
                _next = time.monotonic() + delay
                print(f"Rate limit: shared cooldown {delay:.0f}s", flush=True)
                waited += delay
                if waited > 180 or attempt == 4:
                    _blocked = True
                    raise RuntimeError("Kickbase rate limit: cooldown budget exhausted; retry later")
                continue
            resp.raise_for_status()
            data = resp.json()
            if _cache_enabled:
                _cache[key] = copy.deepcopy(data)
            return data
        raise RuntimeError("Kickbase API rate limit exceeded after 5 attempts")

def enable_analysis_cache():
    global _cache_enabled
    _cache_enabled = True

@atexit.register
def print_request_stats():
    if _cache_enabled:
        print(f"API statistics: GET attempts={_calls}, cache hits={_hits}, HTTP 429={_limits}, runtime={time.monotonic()-_started:.1f}s")
