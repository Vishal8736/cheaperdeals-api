from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from collections import defaultdict, deque

import bcrypt
from fastapi import HTTPException, Request


class NotAuthenticated(Exception):
    pass


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode()[:72], bcrypt.gensalt(rounds=12)).decode()


def check_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode()[:72], hashed.encode())
    except ValueError:
        return False


class LoginLimiter:
    """5 failed logins per 10 minutes per IP. Pass a Database to persist the window in the Setting table, so a
    restart/redeploy does not quietly reset a brute-force attempt in progress; without one it is in-memory only
    (resets on restart) - used when no database is handy, e.g. some tests. Uses wall-clock time (time.time()),
    not time.monotonic(), because a monotonic clock's zero point is arbitrary per process and comparing a value
    saved before a restart against one read after it would be meaningless."""

    def __init__(self, max_attempts: int = 5, window: int = 600, database=None):
        self.max, self.window = max_attempts, window
        self.fails: dict[str, deque] = defaultdict(deque)
        self.database = database

    def _setting_key(self, ip: str) -> str:
        return f"loginfail:{ip}"

    def _load(self, ip: str) -> deque:
        if self.database is None:
            return self.fails[ip]
        from .services import settings_service as S
        with self.database.session() as s:
            raw = S.get(s, self._setting_key(ip), "")
        try:
            return deque(float(x) for x in raw.split(",") if x)
        except ValueError:
            return deque()

    def _store(self, ip: str, q: deque) -> None:
        if self.database is None:
            self.fails[ip] = q
            return
        from .services import settings_service as S
        with self.database.session() as s:
            S.set_value(s, self._setting_key(ip), ",".join(f"{t:.3f}" for t in q))

    def _prune(self, ip: str) -> deque:
        q, now = self._load(ip), time.time()
        before = len(q)
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) != before:
            self._store(ip, q)
        return q

    def blocked(self, ip: str) -> bool:
        return len(self._prune(ip)) >= self.max

    def fail(self, ip: str) -> None:
        q = self._prune(ip)
        q.append(time.time())
        self._store(ip, q)

    def reset(self, ip: str) -> None:
        self.fails.pop(ip, None)
        if self.database is not None:
            self._store(ip, deque())


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        request.session["csrf"] = tok
    return tok


async def verify_csrf(request: Request) -> None:
    expected = request.session.get("csrf", "")
    sent = request.headers.get("x-csrf-token", "")
    if not sent:
        form = await request.form()
        sent = str(form.get("csrf_token", ""))
    if not expected or not hmac.compare_digest(expected.encode(), sent.encode()):  # bytes: a non-ASCII header must be a 403, not a crash
        raise HTTPException(status_code=403, detail="CSRF check failed. Reload the page and try again.")


# ---- 2FA (TOTP, RFC 6238: the 6-digit code in Google Authenticator / Microsoft Authenticator / Authy) -------------
def totp_new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_code(secret: str, at: float | None = None) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    counter = int((time.time() if at is None else at) // 30)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def totp_ok(secret: str, code: str, window: int = 1) -> bool:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != 6 or not secret:
        return False
    now = time.time()
    return any(hmac.compare_digest(totp_code(secret, now + 30 * d), code) for d in range(-window, window + 1))


def totp_uri(secret: str, account: str, issuer: str = "AIO Autonomous Business Framework") -> str:
    from urllib.parse import quote
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}"


# v24.9.1: this project has exactly ONE internal account (full control, no roles, no other "kind" of user) -
# the old admin/operator/viewer split (and the per-path ADMIN_ONLY gating it needed) is gone on purpose, per the
# owner's explicit request. require_login only ever checks ONE thing now: is someone logged in at all.
def require_login(request: Request) -> str:
    user = request.session.get("user")
    if not user:
        raise NotAuthenticated()
    return user


def require_internal_key(request: Request) -> None:
    key = request.app.state.cfg.internal_api_key
    sent = request.headers.get("x-internal-key", "")
    if not key or not hmac.compare_digest(key.encode(), sent.encode()):
        raise HTTPException(status_code=401, detail="Bad internal key")
