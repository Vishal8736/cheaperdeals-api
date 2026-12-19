"""Private gate (v24.45): the whole project lives on ONE Render address.
  public  https://<name>.onrender.com/          the shop (storefront) + the shop API + blog/sitemap/robots
  private https://<name>.onrender.com/<slug>    opens the admin panel for this browser (signed, HttpOnly, remembered for ADMIN_REMEMBER_DAYS (30) days), then login + 2FA as before
Everything that is not public answers a plain 404 - exactly like a page that does not exist - until that cookie is present, so a stranger cannot even see
that a login page exists. The slug is derived from INTERNAL_API_KEY (the local app knows it too), so Render needs no new setting and the slug cannot be guessed.
Machine endpoints keep their own protection: /internal (X-Internal-Key), /webhooks (signatures), the MCP mount (bearer token)."""
from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent / "storefront"
COOKIE = "cd_gate"
COOKIE_AGE = 12 * 3600
PUBLIC_PREFIX = ("/pair/", "/guest/", "/shop/", "/webhooks/", "/internal/", "/static/", "/feed/", "/mcpapi/", "/aiapi/")
PUBLIC_EXACT = {"/mcpapi", "/ping", "/health", "/shop", "/favicon.svg", "/favicon.ico", "/manifest.webmanifest", "/sw.js"}
STORE_FILES = {"app.js", "config.js", "legal.js", "tailwind.css", "favicon.svg", "privacy.html", "terms.html", "refund.html", "shipping.html", "ebooks.html"}
ALIASES = {"/blog": "/shop/blog", "/sitemap.xml": "/shop/sitemap.xml", "/robots.txt": "/shop/robots.txt"}
TYPES = {".js": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8", ".svg": "image/svg+xml"}


def slug_for(internal_key: str, own: str = "") -> str:
    """The secret path word: your own ADMIN_GATE, else 14 characters derived (one way) from INTERNAL_API_KEY."""
    if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", own or ""):
        return own
    return hmac.new((internal_key or "").encode(), b"aio-private-gate-v1", hashlib.sha256).hexdigest()[:14]


def cookie_value(secret_key: str, slug: str) -> str:
    return hmac.new((secret_key or "").encode(), b"gate:" + slug.encode(), hashlib.sha256).hexdigest()[:40]


def _cookies(scope) -> dict:
    out = {}
    for k, v in scope.get("headers", []):
        if k == b"cookie":
            for part in v.decode("latin-1").split(";"):
                if "=" in part:
                    a, b = part.split("=", 1)
                    out[a.strip()] = b.strip()
    return out


class PrivateGate:
    """Pure ASGI middleware (it must rewrite paths and answer before the app sees the request)."""

    def __init__(self, app, cfg):
        self.app, self.cfg = app, cfg
        self.slug = slug_for(cfg.internal_api_key, cfg.admin_gate)
        self.cookie = cookie_value(cfg.secret_key, self.slug)
        self.secure = cfg.is_prod
        self.age = int(getattr(cfg, "remember_days", 0) or 0) * 86400 or COOKIE_AGE

    async def _send(self, send, status: int, body: bytes = b"", headers: list | None = None):
        h = [(b"content-length", str(len(body)).encode()), (b"x-content-type-options", b"nosniff"), (b"x-robots-tag", b"noindex, nofollow")] + (headers or [])
        await send({"type": "http.response.start", "status": status, "headers": h})
        await send({"type": "http.response.body", "body": body})

    async def _file(self, send, name: str, method: str):
        data = (SITE_DIR / name).read_bytes()
        ct = TYPES.get(Path(name).suffix, "application/octet-stream")
        h = [(b"content-type", ct.encode()), (b"cache-control", b"public, max-age=300"), (b"x-frame-options", b"DENY"),
             (b"referrer-policy", b"strict-origin-when-cross-origin"), (b"x-content-type-options", b"nosniff")]
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", str(len(data)).encode())] + h})
        await send({"type": "http.response.body", "body": b"" if method == "HEAD" else data})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        opened = hmac.compare_digest(_cookies(scope).get(COOKIE, ""), self.cookie)
        # 1. the secret link: set the cookie, go to the login page
        if path.rstrip("/") == "/" + self.slug and method in ("GET", "HEAD"):
            ck = f"{COOKIE}={self.cookie}; Path=/; Max-Age={self.age}; HttpOnly; SameSite=Strict" + ("; Secure" if self.secure else "")
            return await self._send(send, 303, b"", [(b"location", b"/login"), (b"set-cookie", ck.encode()), (b"cache-control", b"no-store")])
        # 2. same-origin API for the shop: /api/x -> /x (the Vercel copy of the shop does this with a rewrite)
        if path.startswith("/api/"):
            path = path[4:]
            scope = {**scope, "path": path, "raw_path": path.encode()}
        elif path in ALIASES or path.startswith("/blog/"):
            path = ALIASES.get(path) or "/shop" + path
            scope = {**scope, "path": path, "raw_path": path.encode()}
        # 3. the public shop
        if method in ("GET", "HEAD"):
            if path in ("/", "/index.html", "/store") and not (opened and path == "/"):  # the owner (cookie) sees the dashboard at "/" and the shop at /store
                return await self._file(send, "index.html", method)
            name = path.lstrip("/")
            if name in STORE_FILES:
                return await self._file(send, name, method)
        if path in PUBLIC_EXACT or path.startswith(PUBLIC_PREFIX):
            return await self.app(scope, receive, send)
        # 4. everything else is the admin panel
        if not opened:
            return await self._send(send, 404, b'{"detail":"Not Found"}', [(b"content-type", b"application/json")])

        async def snd(msg):
            if msg["type"] == "http.response.start":
                hs = list(msg.get("headers", [])) + [(b"cache-control", b"no-store"), (b"x-robots-tag", b"noindex, nofollow")]
                if opened:  # v24.63: every use renews the gate cookie, so a phone that is used stays open
                    hs.append((b"set-cookie", (f"{COOKIE}={self.cookie}; Path=/; Max-Age={self.age}; HttpOnly; SameSite=Strict" + ("; Secure" if self.secure else "")).encode()))
                if self.secure:
                    hs.append((b"strict-transport-security", b"max-age=31536000"))
                msg = {**msg, "headers": hs}
            await send(msg)
        return await self.app(scope, receive, snd)
