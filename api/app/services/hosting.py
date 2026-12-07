"""Shop files + small checks used by the launcher. Vercel/Render/GitHub/Neon are driven through their own CLIs (see hostcli.py); no API keys."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import shopcfg as C

SITE_DIR = Path(__file__).resolve().parent.parent / "storefront"
SHIP = ["index.html", "app.js", "tailwind.css", "config.js", "legal.js", "favicon.svg", "privacy.html", "terms.html", "refund.html", "shipping.html", "ebooks.html"]


class HostError(Exception):
    """Kept for callers that catch it; the CLI layer raises hostcli.CliError."""


def site_files(backend_url: str, biz: str = "") -> list[dict]:
    """The shop, ready to upload: every file as text, plus a vercel.json that forwards /api to the backend.
    `biz` (shop | content | affiliate | pod | dropship | ebook) makes a dedicated website for one business or one merged site: its config.js pins SHOP_BIZ;
    the lone 'ebook' site opens straight on the ebook shop (the 'content' merged site keeps the normal index.html, with a nav link to ebooks.html)."""
    out = []
    for name in SHIP:
        data = (SITE_DIR / name).read_text(encoding="utf-8")
        if biz and name == "config.js" and biz != "ebook":
            data = data.replace('window.SHOP_BIZ = "";', f'window.SHOP_BIZ = "{biz}";')
        if biz == "ebook" and name == "index.html":
            data = (SITE_DIR / "ebooks.html").read_text(encoding="utf-8")
        out.append({"file": name, "data": data})
    b = backend_url.rstrip("/")
    cfg = {"rewrites": [{"source": "/api/:path*", "destination": b + "/:path*"},
                        # blog pages are rendered by the backend (real HTML for search engines) and cached at Vercel's edge
                        {"source": "/blog", "destination": b + "/shop/blog"}, {"source": "/blog/:slug", "destination": b + "/shop/blog/:slug"},
                        {"source": "/sitemap.xml", "destination": b + "/shop/sitemap.xml" + (f"?biz={biz}" if biz else "")},
                        {"source": "/robots.txt", "destination": b + "/shop/robots.txt" + (f"?biz={biz}" if biz else "")}],
           "headers": [{"source": "/(.*)", "headers": [{"key": "X-Content-Type-Options", "value": "nosniff"}, {"key": "Referrer-Policy", "value": "strict-origin-when-cross-origin"},
                                                        {"key": "X-Frame-Options", "value": "DENY"}]}]}
    out.append({"file": "vercel.json", "data": json.dumps(cfg, indent=2)})
    return out


def site_fingerprint(backend_url: str) -> str:
    """Hash of the exact shop files we would upload to Vercel (so Start knows when the live site is behind this computer's design)."""
    import hashlib
    h = hashlib.sha256()
    for f in site_files(backend_url):
        h.update(f["file"].encode())
        h.update(f["data"].encode())
    return h.hexdigest()[:16]


def valid_project_name(name: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{1,50}[a-z0-9]", name or ""))


def alive(url: str, path: str = "/ping") -> bool:
    """True when the address answers /ping with 'ok' (works through the Vercel /api rewrite too)."""
    try:
        r = C.client().get(url.rstrip("/") + path, timeout=15)
        return r.status_code == 200 and "ok" in r.text.lower()[:40]
    except Exception:
        return False
