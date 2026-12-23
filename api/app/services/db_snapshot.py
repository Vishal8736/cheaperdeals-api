"""v24.76: keeps the SQLite database alive on Render's free (wiped-on-deploy) disk by saving an ENCRYPTED copy to Vercel Blob (free, Hobby plan).

Why: Neon's free quota ran out and took the whole site down. SQLite needs no outside database; the only weakness of Render free is that its disk is erased
on every deploy/restart, so the file is snapshotted to Vercel Blob every few minutes and restored at start-up when the local file is missing.

Needs one env var on Render: BLOB_READ_WRITE_TOKEN (Vercel > Storage > Blob > create store > copy the token). Without it nothing here runs.
The snapshot is gzip + Fernet-encrypted with a key derived from SECRET_KEY, so the Blob file is unreadable without it.
NOTE: written against Vercel's documented Blob REST API but not run against a real store from the build sandbox; every call is best-effort and never blocks start-up.
"""
from __future__ import annotations

import gzip
import hashlib
import logging
import os
import sqlite3
import tempfile
import threading
import time

import httpx

log = logging.getLogger("cheapedeal.snapshot")
API = "https://blob.vercel-storage.com"
NAME = "cheapedeal/db.snapshot"
EVERY = 600  # seconds


def token() -> str:
    return os.getenv("BLOB_READ_WRITE_TOKEN", "").strip()


def sqlite_path(url: str) -> str:
    return url.split("sqlite:///", 1)[1] if url.startswith("sqlite:///") else ""


def _box(secret: str):
    from ..secretbox import _fernet
    return _fernet(secret)


def _hdr(extra: dict | None = None) -> dict:
    h = {"Authorization": f"Bearer {token()}", "x-api-version": "7"}
    h.update(extra or {})
    return h


def pack(path: str, secret: str) -> bytes:
    """Consistent copy of a live SQLite file (backup API), gzipped and encrypted."""
    with tempfile.TemporaryDirectory() as d:
        tmp = os.path.join(d, "copy.db")
        src, dst = sqlite3.connect(path), sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        with open(tmp, "rb") as f:
            return _box(secret).encrypt(gzip.compress(f.read(), 6))


def unpack(blob: bytes, secret: str) -> bytes:
    return gzip.decompress(_box(secret).decrypt(blob))


def upload(blob: bytes, client: httpx.Client | None = None) -> bool:
    c = client or httpx.Client(timeout=60)
    r = c.put(f"{API}/{NAME}", content=blob, headers=_hdr({"x-add-random-suffix": "0", "x-allow-overwrite": "1", "x-content-type": "application/octet-stream"}))
    return r.status_code < 300


def download(client: httpx.Client | None = None) -> bytes:
    c = client or httpx.Client(timeout=60)
    r = c.get(API, params={"prefix": NAME, "limit": "5"}, headers=_hdr())
    if r.status_code >= 300:
        return b""
    items = [b for b in r.json().get("blobs", []) if b.get("pathname") == NAME]
    if not items:
        return b""
    items.sort(key=lambda b: b.get("uploadedAt", ""), reverse=True)
    g = c.get(items[0]["url"])
    return g.content if g.status_code == 200 else b""


def restore_if_missing(db_url: str, secret: str, client: httpx.Client | None = None) -> str:
    """Start-up: no local database file yet (fresh Render disk) -> bring the last snapshot back. Returns a short reason."""
    path = sqlite_path(db_url)
    if not path or not token():
        return "off"
    if os.path.exists(path) and os.path.getsize(path) > 8192:
        return "local file present"
    try:
        blob = download(client)
        if not blob:
            return "no snapshot yet"
        raw = unpack(blob, secret)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
        log.warning("database restored from Vercel Blob snapshot (%s KB)", len(raw) // 1024)
        return "restored"
    except Exception as e:  # never block start-up
        log.warning("snapshot restore skipped: %s", type(e).__name__)
        return "failed"


def snapshot_once(db_url: str, secret: str, state: dict, client: httpx.Client | None = None) -> str:
    path = sqlite_path(db_url)
    if not path or not token() or not os.path.exists(path):
        return "off"
    try:
        blob = pack(path, secret)
        digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
        if digest == state.get("digest"):
            return "unchanged"
        ok = upload(blob, client)
        if ok:
            state["digest"] = digest
        return "saved" if ok else "upload failed"
    except Exception as e:
        log.warning("snapshot skipped: %s", type(e).__name__)
        return "failed"


def start_loop(db_url: str, secret: str, every: int = EVERY) -> threading.Event | None:
    if not sqlite_path(db_url) or not token():
        return None
    stop, state = threading.Event(), {}

    def go():
        while not stop.wait(every):
            snapshot_once(db_url, secret, state)
        snapshot_once(db_url, secret, state)  # last copy on a clean shutdown

    threading.Thread(target=go, daemon=True, name="db-snapshot").start()
    return stop
