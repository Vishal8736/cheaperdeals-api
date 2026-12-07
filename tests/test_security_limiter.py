from __future__ import annotations

import time

from app.security import LoginLimiter


def test_in_memory_limiter_blocks_after_max_attempts_and_resets():
    lim = LoginLimiter(max_attempts=3, window=600)
    ip = "1.2.3.4"
    assert not lim.blocked(ip)
    for _ in range(3):
        lim.fail(ip)
    assert lim.blocked(ip)
    lim.reset(ip)
    assert not lim.blocked(ip)


def test_in_memory_limiter_prunes_attempts_older_than_the_window(monkeypatch):
    lim = LoginLimiter(max_attempts=2, window=10)
    ip = "1.2.3.4"
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    lim.fail(ip)
    lim.fail(ip)
    assert lim.blocked(ip)
    clock["t"] += 11  # past the 10s window
    assert not lim.blocked(ip)


def test_database_backed_limiter_survives_a_restart(database):
    """The whole point of item C in the inspection report: a restart must not quietly reset a brute-force
    attempt in progress. Simulate a restart by building a brand-new LoginLimiter on the same database."""
    ip = "9.9.9.9"
    before_restart = LoginLimiter(max_attempts=3, window=600, database=database)
    for _ in range(3):
        before_restart.fail(ip)
    assert before_restart.blocked(ip)

    after_restart = LoginLimiter(max_attempts=3, window=600, database=database)  # a fresh instance, like a fresh process
    assert after_restart.blocked(ip)  # must still be blocked - state came from the DB, not memory

    after_restart.reset(ip)
    yet_another = LoginLimiter(max_attempts=3, window=600, database=database)
    assert not yet_another.blocked(ip)  # reset() must persist too


def test_database_backed_limiter_prunes_old_attempts_across_restarts(monkeypatch, database):
    ip = "9.9.9.9"
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    lim = LoginLimiter(max_attempts=2, window=10, database=database)
    lim.fail(ip)
    lim.fail(ip)
    assert lim.blocked(ip)
    clock["t"] += 11
    fresh = LoginLimiter(max_attempts=2, window=10, database=database)
    assert not fresh.blocked(ip)
