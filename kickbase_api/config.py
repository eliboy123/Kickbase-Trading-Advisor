import requests
import time
import threading
import atexit
import copy
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from pathlib import Path

BASE_URL = "https://api.kickbase.com/v4"
_lock = threading.RLock()
_cache = {}
_inflight = {}
_next = 0.0
_calls = _hits = _limits = 0
_blocked = False
_waited = 0
_started = time.monotonic()
_cache_enabled = False
_cooldown_file = Path("runs") / ".api-cooldown"
_slots = threading.BoundedSemaphore(4)

def get_json_with_token(url, token):
    global _next, _calls, _hits, _limits, _blocked, _waited
    key = (token, url)
    while True:
        with _lock:
            if _cache_enabled and key in _cache:
                _hits += 1
                return copy.deepcopy(_cache[key])
            if _blocked:
                raise RuntimeError("Kickbase rate limit: further requests stopped")
            event = _inflight.get(key) if _cache_enabled else None
            if event is None:
                event = threading.Event()
                if _cache_enabled:
                    _inflight[key] = event
                break
        event.wait()
    try:
        for attempt in range(5):
            with _slots:
                while True:
                    with _lock:
                        if _blocked:
                            raise RuntimeError("Kickbase rate limit: further requests stopped")
                        wait = _next - time.monotonic()
                        if wait <= 0:
                            _calls += 1
                            break
                    time.sleep(wait)
                resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=30)
                if resp.status_code == 429:
                    delay = min(60 * 2 ** attempt, 300)
                    retry = resp.headers.get("Retry-After")
                    if retry:
                        try:
                            delay = max(1, int(retry))
                        except ValueError:
                            try:
                                delay = max(1, (parsedate_to_datetime(retry)-datetime.now(timezone.utc)).total_seconds())
                            except (ValueError, TypeError, OverflowError):
                                pass
                    with _lock:
                        _limits += 1
                        new_deadline = time.monotonic() + delay
                        _waited += max(0, new_deadline - max(_next, time.monotonic()))
                        _next = max(_next, new_deadline)
                        if _cache_enabled:
                            try:
                                _cooldown_file.parent.mkdir(parents=True, exist_ok=True)
                                _cooldown_file.write_text(str(time.time() + max(0, _next-time.monotonic())))
                            except OSError:
                                pass
                        print(f"Rate limit: shared cooldown {delay:.0f}s", flush=True)
                        if _waited > 180 or attempt == 4:
                            _blocked = True
                            raise RuntimeError("Kickbase rate limit: cooldown budget exhausted; retry later")
                    continue
                resp.raise_for_status()
                data = resp.json()
                with _lock:
                    if _cache_enabled:
                        _cache[key] = copy.deepcopy(data)
                return data
        raise RuntimeError("Kickbase API rate limit exceeded")
    finally:
        with _lock:
            _inflight.pop(key, None)
            event.set()

def enable_analysis_cache():
    global _cache_enabled
    _cache_enabled = True
    try:
        remaining = float(_cooldown_file.read_text()) - time.time()
    except (OSError, ValueError):
        remaining = 0
    if remaining > 0:
        raise RuntimeError(f"Kickbase cooldown still active for {remaining:.0f}s; retry after expiry")

@atexit.register
def print_request_stats():
    if _cache_enabled:
        print(f"API statistics: GET attempts={_calls}, cache hits={_hits}, HTTP 429={_limits}, runtime={time.monotonic()-_started:.1f}s")
