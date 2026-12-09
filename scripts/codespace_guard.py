"""GitHub Codespaces keeper (v24.43). Free Codespaces = 120 core-hours/month = 60 hours on a 2-core machine, so 24x7 is impossible there
(Render + the keepalive workflow is the real 24x7). This script makes the 60 hours count:
  * keeps the app running (restarts it if it crashes) while the Codespace is up,
  * counts the hours used this month (file), and STOPS the Codespace itself at the monthly budget or the per-session limit,
    so the free hours are never silently burnt by an idle machine and no paid usage can start.
Settings by environment: CS_MONTH_HOURS (default 56 of 60), CS_SESSION_HOURS (default 2.0; daily 2 h ~ 60 h/month)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("CS_STATE", "/workspaces/.cheapedeal-hours.json"))
MONTH_H = float(os.environ.get("CS_MONTH_HOURS", "56"))
SESSION_H = float(os.environ.get("CS_SESSION_HOURS", "2.0"))
TICK = 60.0
SLEEP = time.sleep  # tests replace this


def load(now: float | None = None) -> dict:
    month = time.strftime("%Y-%m", time.gmtime(now or time.time()))
    try:
        d = json.loads(STATE.read_text())
    except (OSError, ValueError):
        d = {}
    if d.get("month") != month:  # GitHub resets the quota on the 1st
        d = {"month": month, "hours": 0.0}
    return d


def save(d: dict) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(d))
    except OSError:
        pass


def verdict(month_hours: float, session_hours: float) -> str:
    """'' = keep running, else the reason to stop."""
    if month_hours >= MONTH_H:
        return f"mahine ka budget ({MONTH_H:g} ghante) poora"
    if session_hours >= SESSION_H:
        return f"is session ke {SESSION_H:g} ghante poore"
    return ""


def stop_codespace() -> None:
    name = os.environ.get("CODESPACE_NAME", "")
    if name:
        subprocess.run(["gh", "codespace", "stop", "-c", name], timeout=120, check=False)


def start_app() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(ROOT / "scripts" / "local_run.py")], cwd=str(ROOT), env={**os.environ, "CHEAPEDEAL_NO_BROWSER": "1"})


def main() -> int:
    t0 = time.time()
    app = start_app()
    last = t0
    while True:
        SLEEP(TICK)
        now = time.time()
        d = load(now)
        d["hours"] = float(d.get("hours", 0)) + (now - last) / 3600
        last = now
        save(d)
        if app.poll() is not None:  # crashed: bring it back
            app = start_app()
        why = verdict(d["hours"], (now - t0) / 3600)
        if why:
            print(f"[guard] Codespace band kar raha hun: {why}.", flush=True)
            app.terminate()
            stop_codespace()
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
