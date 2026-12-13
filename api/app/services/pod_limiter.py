"""Rate-limit guard for the POD suppliers (v24.54).

Printful allows about 120 calls a minute and Printify about 600 (plus 200 publishes per 30 minutes); going over gets the token blocked for a while. So every call
to them goes through here: (1) a minimum gap between two calls to the same host, (2) when the supplier answers HTTP 429 the host is put on a cool-down that
doubles each time (1, 2, 4 ... 15 minutes) and no call is sent until it ends, (3) the agent asks `cooling()` before it starts a run and simply waits.
Kept in memory (one process); a restart only forgets the cool-down, and the first 429 sets it again."""
from __future__ import annotations

import threading
import time
from urllib.parse import urlparse

# seconds between two calls = well under the official limits
MIN_GAP = {"api.printful.com": 0.8, "api.printify.com": 0.4}
DEFAULT_GAP = 0.5
MAX_COOL = 900

_lock = threading.Lock()
_next_ok: dict[str, float] = {}
_cool_until: dict[str, float] = {}
_strikes: dict[str, int] = {}


def _host(url_or_host: str) -> str:
    return (urlparse(url_or_host).hostname or url_or_host) if "//" in url_or_host else url_or_host


def cooling(host: str) -> float:
    """Seconds left of the cool-down for this host (0 = free to call)."""
    return max(0.0, _cool_until.get(_host(host), 0.0) - time.monotonic())


def any_cooling(hosts=("api.printful.com", "api.printify.com")) -> float:
    return max((cooling(h) for h in hosts), default=0.0)


def wait_turn(url: str) -> float:
    """Sleep until this host may be called again; returns the seconds slept. The caller has already checked cooling()."""
    h = _host(url)
    with _lock:
        now = time.monotonic()
        at = max(now, _next_ok.get(h, 0.0))
        _next_ok[h] = at + MIN_GAP.get(h, DEFAULT_GAP)
    pause = at - now
    if pause > 0:
        time.sleep(min(pause, 30))
    return max(pause, 0.0)


def note_status(url: str, status: int, retry_after: float = 0.0) -> None:
    h = _host(url)
    with _lock:
        if status == 429:
            n = _strikes.get(h, 0) + 1
            _strikes[h] = n
            _cool_until[h] = time.monotonic() + max(retry_after, min(MAX_COOL, 60 * 2 ** (n - 1)))
        elif 200 <= status < 400 and _strikes.get(h):
            _strikes[h] = max(0, _strikes[h] - 1)  # healthy again: forgive slowly


def reset() -> None:
    with _lock:
        _next_ok.clear()
        _cool_until.clear()
        _strikes.clear()


def allowance(daily: int, made_today: int, now_hour: float, batch: int) -> int:
    """How many designs may still be made now so the day's quota is spread over 24 hours instead of used up in the first runs
    (a day of 30 designs = about 1.25 an hour, with room for one batch ahead)."""
    due = int(daily * now_hour / 24.0 + 0.999) + batch
    return max(0, min(daily, due) - made_today)
