"""Selling ebooks (v21): public list, order + payment (same payment methods as the shop: manual, UPI, Razorpay), delivery after payment.

Delivery is a secret link (/shop/ebook/download/<token>). It opens only once the order is PAID. Paid happens by: Razorpay signature/webhook (automatic),
or you pressing "Mark paid" for manual/UPI (you see the money in your bank first). Nothing is delivered on the customer's word."""
from __future__ import annotations

import json
import re
import secrets
from decimal import Decimal

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Ebook, EbookOrder
from . import fx, mode as MODE, payments
from . import shopcfg as C
from .shop import allowed_currencies, money, pick_currency, symbol

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
MAX_DOWNLOADS = 25


def number(o: EbookOrder) -> str:
    return f"E{1000 + o.id}"


def open_(db: Session) -> bool:
    return MODE.is_on(db, "ebook") and C.get(db, "shop_on").lower() not in ("false", "0", "no", "off")


def public_config(db: Session) -> dict:
    cur = pick_currency(db)
    return {"name": C.get(db, "shop_name"), "currency": cur, "open": open_(db), "support_email": C.get(db, "shop_support_email"),
            "rates": {c: {"rate": str(fx.rate(db, c)), "symbol": symbol(c)} for c in allowed_currencies(db)},
            "methods": payments.options(db), "razorpay_key": C.get(db, "razorpay_key_id") if "razorpay" in payments.enabled(db) else ""}


def listed(db: Session):
    return db.query(Ebook).filter(Ebook.status == "listed").order_by(Ebook.id.desc())


def public_items(db: Session) -> list[dict]:
    if not open_(db):
        return []
    out = []
    for e in listed(db).limit(60).all():
        try:
            outline = json.loads(e.outline_json or "[]")
        except ValueError:
            outline = []
        out.append({"token": e.token, "title": e.title, "subtitle": e.subtitle, "description": e.description, "outline": outline[:20], "sample": e.sample,
                    "pages": e.pages, "price_usd": str(money(e.price_usd)), "cover": f"/shop/ebooks/{e.token}/cover.png", "kind": e.source, "buy_url": e.external_url or ""})
    return out


def create_order(db: Session, data: dict) -> tuple[EbookOrder, dict]:
    """Raises ValueError (customer-safe text)."""
    if not open_(db):
        raise ValueError("Ebook dukaan abhi band hai.")
    e = listed(db).filter(Ebook.token == str(data.get("ebook", ""))).first()
    if e is None:
        raise ValueError("Ye ebook ab available nahi hai.")
    if e.external_url:
        raise ValueError("Ye ebook bahar ke checkout se bikti hai: Buy button se wahin jaayein.")
    email = str(data.get("email", "")).strip().lower()[:254]
    if not _EMAIL.match(email):
        raise ValueError("Email sahi nahi lag raha (download link yahin aayega).")
    name = re.sub(r"\s+", " ", str(data.get("name", ""))).strip()[:120]
    cur = pick_currency(db, str(data.get("currency", "")))
    total = fx.from_usd(db, money(e.price_usd), cur)
    method = str(data.get("method") or payments.enabled(db)[0])
    o = EbookOrder(token=secrets.token_urlsafe(16), ebook_id=e.id, email=email, name=name, pay_mode=method, total=money(total), currency=cur, total_usd=money(e.price_usd))
    db.add(o)
    db.flush()
    try:
        pay = payments.prepare(db, o, method)
    except ValueError:
        db.rollback()
        raise
    o.pay_data = json.dumps(pay)
    db.flush()
    return o, pay


def site_base(db: Session) -> str:
    from . import business as BZ
    return (BZ.site_of(db, "ebook") or C.get(db, "shop_site_url")).rstrip("/")


def download_url(db: Session, o: EbookOrder) -> str:
    base = site_base(db)
    return f"{base}/api/shop/ebook/download/{o.token}" if base else f"/shop/ebook/download/{o.token}"


def mark_paid(db: Session, o: EbookOrder, payment_id: str = "", by: str = "payment") -> bool:
    """pending -> paid. Safe to call twice. Returns True when this call did the change."""
    if o.status in ("paid", "cancelled", "refunded"):
        return False
    o.status, o.payment_id, o.paid_at = "paid", (payment_id or by)[:128], utcnow()
    e = db.get(Ebook, o.ebook_id)
    if e:
        e.sales = int(e.sales or 0) + 1
    db.flush()
    _email_link(db, o, e)
    from .agents import event
    event(db, "ebook", f"Ebook bika: '{e.title if e else o.ebook_id}' ({o.total} {o.currency}), order {number(o)}.", "ok")
    return True


def _email_link(db: Session, o: EbookOrder, e: Ebook | None) -> None:
    try:
        from . import mailer
        if not (mailer.configured(db) and mailer.customer_enabled(db)) or e is None:
            return
        name = C.get(db, "shop_name")
        body = (f"Hi {o.name or 'there'},\n\nThank you for buying \"{e.title}\". Your payment for order {number(o)} is confirmed.\n\n"
                f"Download your ebook here (keep this link private):\n{download_url(db, o)}\n\n{name}")
        mailer.send_logged(db, o.email, f"{name}: your ebook \"{e.title}\"", body, "system")
    except Exception:
        pass


def status_of(db: Session, o: EbookOrder) -> dict:
    out = {"number": number(o), "status": o.status}
    if o.status == "paid":
        out["download"] = f"/shop/ebook/download/{o.token}"
    return out


def deliver(db: Session, token: str) -> tuple[Ebook, EbookOrder] | None:
    o = db.query(EbookOrder).filter(EbookOrder.token == token, EbookOrder.status == "paid").first()
    if o is None or int(o.downloads or 0) >= MAX_DOWNLOADS:
        return None
    e = db.get(Ebook, o.ebook_id)
    if e is None or not e.pdf:
        return None
    o.downloads = int(o.downloads or 0) + 1
    return e, o


def refund(db: Session, o: EbookOrder) -> tuple[bool, str]:
    if o.status != "paid":
        return False, "Sirf paid order ka refund hota hai."
    ok, msg = payments.refund(db, o)
    if ok:
        o.status = "refunded"
        e = db.get(Ebook, o.ebook_id)
        if e and int(e.sales or 0) > 0:
            e.sales = int(e.sales) - 1
    return ok, msg


def revenue(db: Session, days: int = 30) -> Decimal:
    from datetime import timedelta
    since = utcnow() - timedelta(days=days)
    return sum((Decimal(o.total_usd) for o in db.query(EbookOrder).filter(EbookOrder.status == "paid", EbookOrder.paid_at >= since).all()), Decimal("0"))
