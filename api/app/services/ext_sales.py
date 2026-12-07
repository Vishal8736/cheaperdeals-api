"""Outside checkout for ebooks (v23): Gumroad / Payhip / Lemon Squeezy / any page that sells your PDF and delivers it itself.
You create the product THERE (their APIs mostly cannot create products), then paste its buy link on the Ebook page: our shop then sends the customer to that link
instead of our own checkout. For Gumroad only, we can also READ your sales (GET /v2/sales with your access token) so they show in the P&L. Sales are read-only rows:
we never touch money or deliver files for these. Gumroad's response shape here is from memory of its public API, NOT verified live; parsing is tolerant and a row is
stored only if the service returned it."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlparse

from sqlalchemy.orm import Session

from ..connectors import affiliate_sources as AS
from ..models import Ebook, ExtSale, utcnow
from . import settings_service as S
from . import traffic as T

log = logging.getLogger("cheapedeal.ebook")
API = "https://api.gumroad.com/v2/sales"
MAX_PAGES = 5


def clean_link(url: str) -> str:
    """'' (clears) or a normal https:// address."""
    url = (url or "").strip()
    if not url:
        return ""
    u = urlparse(url)
    if u.scheme != "https" or not u.hostname or "." not in u.hostname or len(url) > 600:
        raise ValueError("Link https:// se shuru hone wala poora address hona chahiye (Gumroad/Payhip/Lemon Squeezy ka product link).")
    return url


def save_token(db: Session, token: str) -> None:
    T.save_secret(db, "gumroad_token_enc", token)


def has_token(db: Session) -> bool:
    return bool(T._secret(db, "gumroad_token_enc"))


def _money(v) -> Decimal:
    try:
        return Decimal(str(v)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def _when(v) -> datetime:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return utcnow()


def _match(db: Session, name: str, permalink: str):
    for e in db.query(Ebook).filter(Ebook.external_url != "").all():
        if permalink and permalink in e.external_url:
            return e
    return db.query(Ebook).filter(Ebook.title == name).first()


def sync_gumroad(db: Session) -> dict:
    """-> {new, updated, error}. Idempotent: a sale id is stored once; a later refund updates the row."""
    tok = T._secret(db, "gumroad_token_enc")
    res = {"new": 0, "updated": 0, "error": ""}
    if not tok:
        return {**res, "error": "Gumroad token set nahi hai."}
    url = API + "?" + urlencode({"access_token": tok})
    for _ in range(MAX_PAGES):
        try:
            st, raw = AS.request("GET", url, {}, None, timeout=30.0)
        except Exception as e:
            return {**res, "error": f"Gumroad tak pahunch nahi paye: {str(e)[:100]}"}
        if st in (401, 403):
            return {**res, "error": "Gumroad token galat ya permission nahi."}
        if st >= 400:
            return {**res, "error": f"Gumroad ne mana kiya (HTTP {st})."}
        try:
            data = json.loads(raw)
        except ValueError:
            return {**res, "error": "Gumroad ka jawab samajh nahi aaya."}
        if not isinstance(data, dict) or data.get("success") is False:
            return {**res, "error": "Gumroad ne success nahi bataya."}
        for s in data.get("sales", []) or []:
            sid = str(s.get("id", ""))[:80]
            if not sid:
                continue
            refunded = bool(s.get("refunded") or s.get("chargedback"))
            row = db.query(ExtSale).filter(ExtSale.source == "gumroad", ExtSale.ext_id == sid).first()
            if row is not None:
                if row.refunded != refunded:
                    row.refunded = refunded
                    res["updated"] += 1
                continue
            cents = s.get("price")
            amount = _money(Decimal(str(cents)) / 100) if isinstance(cents, (int, float)) or str(cents).isdigit() else _money(s.get("formatted_total_price", "0").lstrip("$"))
            e = _match(db, str(s.get("product_name", "")), str(s.get("product_permalink", "")))
            db.add(ExtSale(source="gumroad", ext_id=sid, ebook_id=e.id if e else None, title=str(s.get("product_name", ""))[:200], amount_usd=amount,
                           refunded=refunded, occurred_at=_when(s.get("created_at"))))
            res["new"] += 1
        nxt = data.get("next_page_url")
        if not nxt:
            break
        url = ("https://api.gumroad.com" + nxt if str(nxt).startswith("/") else str(nxt))
        if not url.startswith("https://api.gumroad.com/"):
            break
        url += ("&" if "?" in url else "?") + urlencode({"access_token": tok}) if "access_token" not in url else ""
    db.flush()
    S.set_value(db, "gumroad_last_sync", utcnow().isoformat(timespec="minutes"))
    return res
