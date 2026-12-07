"""Browser driver for the dropship browser agent (v22): talks Chrome DevTools Protocol (CDP) to the Obscura headless browser (github.com/h4ckf0r0day/obscura,
Rust, Apache-2.0) or to ANY CDP browser you point it at (for example Chrome started with --remote-debugging-port=9222).

Honest limits: written from Obscura's published description (CDP-compatible, `obscura serve`), NOT run against a real Obscura here. If its flags differ on your build,
set the launch command or an external CDP address on the Browser page. Obscura is headless: there is no window to watch, so "live" = the dashboard Live view
(a screenshot that refreshes + click/type forwarding). Nothing here solves CAPTCHAs."""
from __future__ import annotations

import base64
import json
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

import httpx

from . import settings_service as S

log = logging.getLogger("cheapedeal.browser")
VIEW_W, VIEW_H = 1280, 800
CMD_TIMEOUT = 30


class BrowserError(Exception):
    pass


class Cdp:
    """One tab over a CDP websocket (flat sessions when the browser supports Target.*, otherwise the connection itself is the tab). Thread-safe: one command at a time."""

    def __init__(self, ws_url: str):
        from websockets.sync.client import connect
        try:
            self.ws = connect(ws_url, max_size=32 * 1024 * 1024, open_timeout=10, compression=None)
        except Exception as e:
            raise BrowserError(f"Browser se connect nahi hua ({ws_url}): {e}")
        self.lock = threading.RLock()
        self._id = 0
        self.session: Optional[str] = None
        try:
            tid = self.send("Target.createTarget", {"url": "about:blank"}, flat=False).get("targetId")
            self.session = self.send("Target.attachToTarget", {"targetId": tid, "flatten": True}, flat=False).get("sessionId")
        except BrowserError:
            self.session = None  # a browser that serves one page per socket: talk to it directly
        for m, p in (("Page.enable", {}), ("Runtime.enable", {}),
                     ("Emulation.setDeviceMetricsOverride", {"width": VIEW_W, "height": VIEW_H, "deviceScaleFactor": 1, "mobile": False})):
            try:
                self.send(m, p)
            except BrowserError:
                pass  # optional on a minimal browser

    def send(self, method: str, params: Optional[dict] = None, flat: bool = True, timeout: float = CMD_TIMEOUT) -> dict:
        with self.lock:
            self._id += 1
            mid = self._id
            msg = {"id": mid, "method": method, "params": params or {}}
            if flat and self.session:
                msg["sessionId"] = self.session
            self.ws.send(json.dumps(msg))
            end = time.monotonic() + timeout
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    raise BrowserError(f"Browser ne {method} ka jawab nahi diya")
                try:
                    raw = self.ws.recv(timeout=left)
                except TimeoutError:
                    raise BrowserError(f"Browser ne {method} ka jawab nahi diya")
                except Exception as e:
                    raise BrowserError(f"Browser connection toota: {e}")
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                if data.get("id") != mid:  # an event or a stale answer: skip
                    continue
                if "error" in data:
                    raise BrowserError(f"{method}: {str(data['error'].get('message', data['error']))[:160]}")
                return data.get("result", {})

    # ---- page actions ----------------------------------------------------------------------------
    def evaluate(self, expr: str):
        r = self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if r.get("exceptionDetails"):
            raise BrowserError("Page par script chali nahi")
        return (r.get("result") or {}).get("value")

    def goto(self, url: str, wait: float = 25.0) -> None:
        self.send("Page.navigate", {"url": url})
        end = time.monotonic() + wait
        while time.monotonic() < end:
            try:
                if self.evaluate("document.readyState") in ("complete", "interactive"):
                    break
            except BrowserError:
                pass
            time.sleep(0.4)
        time.sleep(0.8)  # let late scripts finish

    def html(self) -> str:
        return str(self.evaluate("document.documentElement.outerHTML") or "")

    def title(self) -> str:
        return str(self.evaluate("document.title") or "")

    def url(self) -> str:
        return str(self.evaluate("location.href") or "")

    def screenshot(self) -> bytes:
        r = self.send("Page.captureScreenshot", {"format": "png"})
        return base64.b64decode(r.get("data", ""))

    def click_at(self, x: float, y: float) -> None:
        for t in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent", {"type": t, "x": x, "y": y, "button": "left", "clickCount": 1})

    def type_text(self, text: str) -> None:
        self.send("Input.insertText", {"text": text[:500]})

    def press(self, key: str) -> None:
        codes = {"Enter": 13, "Tab": 9, "Backspace": 8, "Escape": 27}
        c = codes.get(key)
        if c is None:
            return
        for t in ("keyDown", "keyUp"):
            self.send("Input.dispatchKeyEvent", {"type": t, "key": key, "windowsVirtualKeyCode": c, "text": "\r" if key == "Enter" and t == "keyDown" else ""})

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


# ---- finding / starting the browser ----------------------------------------------------------------
def find_binary(db) -> str:
    p = S.get(db, "obscura_path", "").strip().strip('"')
    if p and Path(p).exists():
        return p
    for cand in (shutil.which("obscura"), "obscura.exe", "tools/obscura/obscura.exe", "obscura/obscura.exe", "tools/obscura/obscura", "obscura/obscura"):
        if cand and Path(cand).exists():
            return str(Path(cand))
    return shutil.which("obscura") or ""


def settings(db) -> dict:
    return {"cdp_url": S.get(db, "browser_cdp_url", "").strip(), "port": int(S.get(db, "browser_port", "9222") or 9222),
            "args": S.get(db, "obscura_args", "serve --port {port}").strip() or "serve --port {port}", "binary": find_binary(db)}


_proc: Optional[subprocess.Popen] = None


def _ws_from_http(base: str) -> str:
    base = base.rstrip("/")
    if base.startswith(("ws://", "wss://")):
        return base
    try:
        r = httpx.get(base + "/json/version", timeout=3)
        if r.status_code == 200 and r.json().get("webSocketDebuggerUrl"):
            return str(r.json()["webSocketDebuggerUrl"])
    except Exception:
        pass
    return base.replace("http://", "ws://").replace("https://", "wss://") + "/devtools/browser"


def ensure_server(db) -> str:
    """-> websocket address of a running CDP browser. Starts Obscura if needed (only on this computer)."""
    global _proc
    st = settings(db)
    if st["cdp_url"]:
        return _ws_from_http(st["cdp_url"])
    if not st["binary"]:
        raise BrowserError("Obscura mila nahi. Obscura ka exe download karo (github.com/h4ckf0r0day/obscura/releases), uska path Browser page par daalo, "
                           "ya kisi bhi CDP browser ka address (http://127.0.0.1:9222) do.")
    base = f"http://127.0.0.1:{st['port']}"
    try:
        return _ws_from_http(base)  # already running
    except Exception:
        pass
    if _proc is None or _proc.poll() is not None:
        args = st["args"].replace("{port}", str(st["port"])).split()
        try:
            _proc = subprocess.Popen([st["binary"], *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise BrowserError(f"Obscura chala nahi paya: {e}")
    for _ in range(40):
        time.sleep(0.5)
        try:
            if httpx.get(base + "/json/version", timeout=2).status_code == 200:
                return _ws_from_http(base)
        except Exception:
            if _proc.poll() is not None:
                raise BrowserError("Obscura turant band ho gaya. Launch flags (Browser page) check karo.")
    return _ws_from_http(base)


def open_cdp(db) -> Cdp:
    return Cdp(ensure_server(db))


def stop_server() -> None:
    global _proc
    if _proc is not None and _proc.poll() is None:
        _proc.terminate()
    _proc = None
