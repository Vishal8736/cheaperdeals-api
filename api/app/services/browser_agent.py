"""Dropship browser agent (v22): for supplier sites that have NO API, a real (headless) browser reads the page like a person would.

What it does: reads product pages you queue (title, price, photo -> a dropship DRAFT), re-reads prices/stock of those products, and runs your own simple recipes.
What it will NOT do: solve CAPTCHAs, log in for you, or buy anything. When a page shows a CAPTCHA / "verify you are human" wall the task PAUSES (needs_human),
you are notified (Telegram + alerts + the companion), you open the Live view, solve it yourself, press "Solved, continue" and the agent carries on from the same page."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import threading
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from html import unescape
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import BrowserTask, Product
from . import obscura
from . import settings_service as S
from .agents import event
from .pricing import sell_price

log = logging.getLogger("cheapedeal.browser")
HUMAN_WAIT_HOURS = 24
MAX_ATTEMPTS = 3

# ---- the one live browser tab (this computer only) ------------------------------------------------
_lock = threading.RLock()
SESSION: dict = {"cdp": None, "task": None}
FACTORY = lambda db: obscura.open_cdp(db)  # noqa: E731  (tests swap this for a fake page)


def session(db):
    with _lock:
        if SESSION["cdp"] is None:
            SESSION["cdp"] = FACTORY(db)
        return SESSION["cdp"]


def drop_session() -> None:
    with _lock:
        c, SESSION["cdp"], SESSION["task"] = SESSION["cdp"], None, None
    if c is not None:
        try:
            c.close()
        except Exception:
            pass


# ---- CAPTCHA / bot-wall detection (detection only) ---------------------------------------------------
MARKERS = (
    ("recaptcha", re.compile(r"google\.com/recaptcha|g-recaptcha|grecaptcha\.", re.I)),
    ("hcaptcha", re.compile(r"hcaptcha\.com|class=[\"'][^\"']*h-captcha", re.I)),
    ("turnstile", re.compile(r"challenges\.cloudflare\.com/turnstile|cf-turnstile", re.I)),
    ("cloudflare", re.compile(r"cf-chl-|id=[\"']challenge-form|/cdn-cgi/challenge-platform", re.I)),
    ("arkose", re.compile(r"arkoselabs\.com|funcaptcha", re.I)),
)
TEXTS = re.compile(r"verify (that )?you are (a )?human|are you a robot|i'?m not a robot|unusual traffic from your|press (and|&) hold|checking your browser before|"
                   r"please complete the security check|enable javascript and cookies to continue|access to this page has been denied", re.I)
TITLES = re.compile(r"just a moment|attention required|security check|are you a robot|access denied|captcha|verify you are human", re.I)


def detect_captcha(html: str, title: str = "") -> str:
    """'' when the page looks normal, otherwise which kind of wall it looks like. A heuristic: it can miss one or flag a normal page, which is why a human is asked."""
    h = html or ""
    for kind, rx in MARKERS:
        if rx.search(h):
            # a product page may only *load* the script in the background: count it only when the page has little real content
            if kind in ("recaptcha", "hcaptcha", "turnstile") and _has_product(h):
                continue
            return kind
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", h, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    if TITLES.search(title or "") and len(text.split()) < 400:
        return "bot-wall"
    if TEXTS.search(text) and len(text.split()) < 600:
        return "bot-wall"
    return ""


def _has_product(html: str) -> bool:
    return bool(re.search(r'"@type"\s*:\s*"Product"|property=["\']og:type["\'][^>]*product|itemtype=["\'][^"\']*Product', html, re.I))


# ---- reading a product page -------------------------------------------------------------------------
def _num(v) -> Decimal | None:
    try:
        s = re.sub(r"[^\d.,]", "", str(v))
        if "," in s and "." in s:
            s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
        elif "," in s:
            s = s.replace(",", ".") if re.search(r",\d{1,2}$", s) else s.replace(",", "")
        d = Decimal(s)
        return d if d > 0 else None
    except (InvalidOperation, ValueError):
        return None


def _jsonld(html: str):
    for m in re.finditer(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I):
        try:
            data = json.loads(unescape(m.group(1)).strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                if "@graph" in d:
                    stack.extend(d["@graph"] if isinstance(d["@graph"], list) else [d["@graph"]])
                t = d.get("@type")
                if t == "Product" or (isinstance(t, list) and "Product" in t):
                    yield d


def _meta(html: str, prop: str) -> str:
    m = re.search(r"<meta[^>]+(?:property|name)=[\"']%s[\"'][^>]*content=[\"']([^\"']*)[\"']" % re.escape(prop), html, re.I) or \
        re.search(r"<meta[^>]+content=[\"']([^\"']*)[\"'][^>]*(?:property|name)=[\"']%s[\"']" % re.escape(prop), html, re.I)
    return unescape(m.group(1)).strip() if m else ""


def extract_product(html: str, url: str) -> dict:
    """{title, price, currency, image, description, in_stock} from structured data (JSON-LD Product), then OpenGraph tags, then <title>. Missing = ''/None."""
    out = {"title": "", "price": None, "currency": "", "image": "", "description": "", "in_stock": True}
    for p in _jsonld(html):
        out["title"] = str(p.get("name", ""))[:255]
        out["description"] = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", str(p.get("description", ""))))).strip()[:1500]
        img = p.get("image")
        out["image"] = str((img[0] if isinstance(img, list) and img else img.get("url") if isinstance(img, dict) else img) or "")
        offers = p.get("offers")
        offers = offers[0] if isinstance(offers, list) and offers else offers
        if isinstance(offers, dict):
            out["price"] = _num(offers.get("price") or offers.get("lowPrice"))
            out["currency"] = str(offers.get("priceCurrency", ""))
            out["in_stock"] = "OutOfStock" not in str(offers.get("availability", "")) and "SoldOut" not in str(offers.get("availability", ""))
        if out["title"] and out["price"]:
            break
    out["title"] = out["title"] or _meta(html, "og:title") or unescape((re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I) or [None, ""])[1]).strip()
    out["image"] = out["image"] or _meta(html, "og:image")
    out["description"] = out["description"] or _meta(html, "og:description") or _meta(html, "description")
    if out["price"] is None:
        out["price"] = _num(_meta(html, "product:price:amount") or _meta(html, "og:price:amount"))
        out["currency"] = out["currency"] or _meta(html, "product:price:currency") or _meta(html, "og:price:currency")
    if out["image"].startswith("//"):
        out["image"] = "https:" + out["image"]
    elif out["image"].startswith("/"):
        u = urlparse(url)
        out["image"] = f"{u.scheme}://{u.netloc}{out['image']}"
    out["title"] = re.sub(r"\s+", " ", out["title"]).strip()[:255]
    return out


# ---- tasks -------------------------------------------------------------------------------------------
def valid_url(url: str) -> bool:
    u = urlparse((url or "").strip())
    return u.scheme in ("http", "https") and bool(u.netloc) and "." in u.netloc and len(url) < 1000 and u.hostname not in ("localhost", "127.0.0.1", "0.0.0.0")


def add_urls(db: Session, text: str, kind: str = "product") -> tuple[int, int]:
    """One URL per line. -> (added, skipped). Skips bad links and links already queued/read."""
    added = skipped = 0
    seen: set[str] = set()
    for line in text.splitlines():
        url = line.strip()
        if not url:
            continue
        if url in seen or not valid_url(url) or db.query(BrowserTask).filter(BrowserTask.url == url, BrowserTask.kind == kind, BrowserTask.status.in_(("queued", "running", "needs_human", "done"))).first():
            skipped += 1
            continue
        seen.add(url)
        db.add(BrowserTask(kind=kind, url=url))
        added += 1
    return added, skipped


def enabled(db: Session) -> bool:
    return S.get(db, "browser_on", "false") == "true"


def config(db: Session) -> dict:
    st = obscura.settings(db)
    return {**st, "on": enabled(db), "batch": max(1, min(10, int(S.get(db, "browser_batch", "3") or 3))), "watch_hours": max(1, min(168, int(S.get(db, "browser_watch_hours", "24") or 24))),
            "markup": S.get(db, "browser_markup", "") or S.get(db, "markup_pct", "100")}


def _product_from(db: Session, t: BrowserTask, info: dict) -> Product | None:
    vid = "br-" + hashlib.sha1(t.url.encode()).hexdigest()[:14]
    p = db.query(Product).filter(Product.supplier_vid == vid, Product.supplier_connection_id.is_(None)).first()
    cost = info["price"]
    if cost is None or not info["title"]:
        return None
    try:
        markup = Decimal(config(db)["markup"] or "100")
    except InvalidOperation:
        markup = Decimal("100")
    sell = sell_price(cost, markup, S.get(db, "price_ending"))
    if p is None:
        p = Product(store_product_id=f"draft-{secrets.token_hex(5)}", sku=vid.upper(), title=info["title"], supplier_vid=vid, supplier_price=cost, selling_price=sell,
                    stock=5 if info["in_stock"] else 0, supplier_connection_id=None, supplier_product_id=t.url[:255], image_url=info["image"][:600], description=info["description"],
                    category="", source="browser", listing_status="draft", last_synced_at=utcnow())
        db.add(p)
    else:
        p.supplier_price, p.selling_price, p.stock, p.last_synced_at = cost, sell, (5 if info["in_stock"] else 0), utcnow()
    db.flush()
    return p


def _notify_human(db: Session, rt, t: BrowserTask, kind: str) -> None:
    host = urlparse(t.url).netloc
    link = f"{rt.cfg.public_url.rstrip('/')}/browser" if getattr(rt.cfg, "public_url", "") else "/browser"
    try:
        rt.alert(db, level="warning", source="browser", dedupe_key=f"captcha-{t.id}", dedupe_hours=2,
                 message=f"Browser agent {host} par {kind} CAPTCHA/bot-check par ruk gaya. Browser page ka Live view kholo, khud solve karo, phir 'Solved, continue' dabao. Link: {link}")
    except Exception:
        log.exception("could not raise the captcha alert")
    event(db, "browser", f"{host}: {kind} dikha. Task ruka hai: tumhara intezar (Browser page > Live view).", "warn")


RECIPE_JS = {
    "click": "(()=>{const e=document.querySelector(%s);if(!e)return false;e.click();return true})()",
    "extract": "(()=>{const e=document.querySelector(%s);return e?(e.innerText||e.textContent||'').trim().slice(0,500):null})()",
    "scroll": "(()=>{window.scrollBy(0,%s);return true})()",
}


def _recipe(b, t: BrowserTask) -> dict:
    """Steps: goto {url} | wait {sec<=10} | click {selector} | scroll {px} | extract {selector, as}. No typing, no logins, no purchases."""
    out: dict = {}
    try:
        steps = json.loads(t.recipe_json or "[]")
    except ValueError:
        raise ValueError("Recipe JSON sahi nahi hai")
    if not isinstance(steps, list) or not steps or len(steps) > 30:
        raise ValueError("Recipe mein 1 se 30 steps chahiye")
    import time
    for s in steps:
        do = str(s.get("do", ""))
        if do == "goto":
            if not valid_url(str(s.get("url", ""))):
                raise ValueError("goto ka url galat hai")
            b.goto(str(s["url"]))
        elif do == "wait":
            time.sleep(max(0, min(10, float(s.get("sec", 1)))))
        elif do in ("click", "extract"):
            val = b.evaluate(RECIPE_JS[do] % json.dumps(str(s.get("selector", ""))[:200]))
            if do == "extract":
                out[str(s.get("as") or s.get("selector"))[:40]] = val
            elif val is False:
                raise ValueError(f"click: '{s.get('selector')}' nahi mila")
        elif do == "scroll":
            b.evaluate(RECIPE_JS["scroll"] % int(max(-5000, min(5000, int(s.get("px", 600))))))
        else:
            raise ValueError(f"Anjaan step '{do}'")
        h, ti = b.html(), b.title()
        if detect_captcha(h, ti):
            raise _Wall(detect_captcha(h, ti))
    return out


class _Wall(Exception):
    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def _work(db: Session, rt, b, t: BrowserTask, resume: bool) -> str:
    """Run one task on the open tab. Returns done | needs_human. Raises on real errors."""
    if t.kind == "recipe":
        t.result_json = json.dumps(_recipe(b, t), ensure_ascii=False)
        t.note = "Recipe poori hui"
        return "done"
    if not resume or urlparse(b.url()).netloc != urlparse(t.url).netloc:  # after a restart the tab is blank: open the page again
        b.goto(t.url)
    html, title = b.html(), b.title()
    kind = detect_captcha(html, title)
    if kind:
        raise _Wall(kind)
    info = extract_product(html, t.url)
    if t.kind == "watch" and t.product_id:
        p = db.get(Product, t.product_id)
        if p is None or info["price"] is None:
            raise ValueError("Price page se padh nahi paya")
        old = p.supplier_price
        p.supplier_price, p.stock, p.last_synced_at = info["price"], (5 if info["in_stock"] else 0), utcnow()
        try:
            markup = Decimal(config(db)["markup"] or "100")
        except InvalidOperation:
            markup = Decimal("100")
        p.selling_price = sell_price(info["price"], markup, S.get(db, "price_ending"))
        t.note = f"Price {old} -> {info['price']}" + ("" if info["in_stock"] else ", stock khatam")
        t.result_json = json.dumps({"price": str(info["price"]), "in_stock": info["in_stock"]})
        return "done"
    p = _product_from(db, t, info)
    if p is None:
        raise ValueError("Page par product ka naam/price nahi mila (structured data nahi hai). Recipe ya haath se product jodo.")
    t.product_id = p.id
    t.note = f"Draft product bana: {p.title[:60]} (cost {p.supplier_price})"
    t.result_json = json.dumps({"title": info["title"], "price": str(info["price"]), "currency": info["currency"], "image": info["image"]})
    return "done"


def run(db: Session, rt, cfg) -> dict:
    res = {"done": 0, "waiting": 0, "errors": 0, "note": ""}
    if S.get_bool(db, "paused"):
        return {**res, "paused": True}
    if not enabled(db):
        return {**res, "off": True}
    now = utcnow()
    _queue_watches(db)
    # a person is expected to solve a wall: nothing else uses the single tab meanwhile
    waiting = db.query(BrowserTask).filter(BrowserTask.status == "needs_human").order_by(BrowserTask.id).first()
    if waiting is not None:
        if now - waiting.updated_at > timedelta(hours=HUMAN_WAIT_HOURS):
            waiting.status, waiting.note = "error", f"{HUMAN_WAIT_HOURS} ghante mein kisi ne CAPTCHA solve nahi kiya"
            drop_session()
            db.commit()
        else:
            return {**res, "waiting": 1, "note": "CAPTCHA par ruka hai: Live view mein solve karo"}
    q = db.query(BrowserTask).filter(BrowserTask.status == "queued").order_by(BrowserTask.id).limit(config(db)["batch"]).all()
    if not q:
        return res
    try:
        b = session(db)
    except Exception as e:
        res["note"] = str(e)[:200]
        res["errors"] = 1
        event(db, "browser", f"Browser khula nahi: {str(e)[:160]}", "warn")
        return res
    for t in q:
        t.status, t.attempts = "running", int(t.attempts or 0) + 1
        db.commit()
        SESSION["task"] = t.id
        resume = (t.note or "").startswith("resume")
        try:
            out = _work(db, rt, b, t, resume)
            t.status = out
            res["done"] += 1
        except _Wall as w:
            t.status, t.captcha_kind, t.note = "needs_human", w.kind, f"{w.kind} par ruka: Live view mein solve karo"
            db.commit()
            _notify_human(db, rt, t, w.kind)
            res["waiting"] += 1
            break  # keep the tab exactly where it is for the human
        except Exception as e:
            log.warning("browser task %s failed: %s", t.id, e)
            t.note = str(e)[:300]
            t.status = "queued" if t.attempts < MAX_ATTEMPTS and "connection" in str(e).lower() else "error"
            res["errors"] += 1
            if "connect" in str(e).lower() or "jawab nahi" in str(e).lower():
                drop_session()
                break
        db.commit()
    if res["done"]:
        event(db, "browser", f"{res['done']} page padhe", "ok")
    return res


def resume(db: Session, task_id: int) -> bool:
    """The person says the wall is solved: the same page is read again (no new navigation)."""
    t = db.get(BrowserTask, task_id)
    if t is None or t.status != "needs_human":
        return False
    t.status, t.note = "queued", "resume: insaan ne solve kiya"
    return True


def _queue_watches(db: Session) -> None:
    hours = config(db)["watch_hours"]
    due = utcnow() - timedelta(hours=hours)
    for p in db.query(Product).filter(Product.source == "browser", Product.listing_status == "listed", Product.last_synced_at < due).limit(10).all():
        if not db.query(BrowserTask).filter(BrowserTask.product_id == p.id, BrowserTask.kind == "watch", BrowserTask.status.in_(("queued", "running", "needs_human"))).first():
            db.add(BrowserTask(kind="watch", url=p.supplier_product_id, product_id=p.id))
    db.flush()
