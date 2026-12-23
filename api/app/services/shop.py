"""The public website's brain: what it shows, how an order is priced, and how a paid order enters the engine.

Rules that keep it safe:
  * The browser never sends prices. Every price, shipping and total is recomputed here from the Products table (USD) and the exchange
    rates (Strategy page), then shown in the customer's chosen currency.
  * An order only enters the engine (and so only spends supplier money) after it is PAID: gateway signature / admin Mark paid
    check, or you pressed "Mark paid" after the money arrived.
  * Nothing here talks to the database unless a request needs it, so /ping and cached product lists cost the server nothing.
"""
from __future__ import annotations

import json
import re
import secrets
import time
from decimal import Decimal

from sqlalchemy.orm import Session

from ..adapters.base import NormalizedItem, NormalizedOrder
from ..models import Order, Product, ShopOrder, Subscriber
from . import fx, payments
from . import business as BZ
from . import mode as MODE
from .shopcfg import DEFAULTS, SYMBOLS, configure, get, money, read_secret, save_secret, symbol  # noqa: F401  (re-exported for the routers)

MAX_LINES, MAX_QTY = 20, 20


# ---- what the website shows ----------------------------------------------------------------------
_cache: dict[str, tuple[float, object]] = {}
CACHE_SECONDS = 30


def drop_cache() -> None:
    _cache.clear()


def allowed_currencies(db: Session) -> list[str]:
    """Currencies a customer may choose: the ones listed on the Website page that also have an exchange rate."""
    if fx.get(db, "INR") is None:
        fx.ensure_seed(db)
    want = [c.strip().upper() for c in get(db, "shop_currencies").split(",") if c.strip()]
    out = [c for c in dict.fromkeys(want) if fx.get(db, c) is not None]
    return out or ["USD"]


def pick_currency(db: Session, wanted: str = "") -> str:
    ok = allowed_currencies(db)
    w = (wanted or "").strip().upper()
    if w in ok:
        return w
    d = (get(db, "shop_currency") or "USD").upper()
    return d if d in ok else ok[0]


def public_config(db: Session, biz: str = "") -> dict:
    cur = pick_currency(db)
    rates = {c: {"rate": str(fx.rate(db, c)), "symbol": symbol(c)} for c in allowed_currencies(db)}
    return {"name": get(db, "shop_name"), "tagline": get(db, "shop_tagline"), "announce": get(db, "shop_announce"), "currency": cur, "rates": rates,
            "ship_flat_usd": str(money(get(db, "shop_ship_flat") or 0)), "free_over_usd": str(money(get(db, "shop_free_over") or 0)),
            "methods": payments.options(db), "razorpay_key": get(db, "razorpay_key_id") if "razorpay" in payments.enabled(db) else "",
            "countries": [c.strip().upper() for c in get(db, "shop_countries").split(",") if c.strip()],
            "support_email": get(db, "shop_support_email"), "delivery_days": get(db, "shop_delivery_days"), "address": get(db, "shop_address"),
            "open": get(db, "shop_on").lower() not in ("false", "0", "no", "off"),
            "mode": "affiliate" if (biz in ("affiliate", "content") or (not biz and MODE.is_affiliate(db)) or (biz in ("pod", "dropship") and not MODE.is_on(db, biz))) else "dropship",
            "biz": biz}  # affiliate (and the "content" merged site, which is affiliate + ebook): no cart or checkout; every product is a "Buy at <merchant>" link


def sellable(db: Session):
    return db.query(Product).filter(Product.active.is_(True), Product.auto_hidden.is_(False), Product.listing_status == "listed",
                                    Product.stock > 0, Product.selling_price > 0)


COLOUR_HEX = {"black": "1F2430", "white": "F7F7F7", "navy": "1B2A49", "tan": "D2B48C", "red": "C0392B", "royal": "2B50AA", "forest": "2D5A3D", "grey": "8E949B", "gray": "8E949B",
              "sport grey": "A9ADB3", "heather": "9AA0A6", "olive": "6B7A3A", "mustard": "D9A521", "maroon": "6D1F2F", "pink": "E8A0BF", "sand": "E0D3B8", "natural": "EDE6D6", "light blue": "A9C8E8", "purple": "5B3F8C", "orange": "E67E22"}


def colour_hex(name: str) -> str:
    n = (name or "").strip().lower()
    return COLOUR_HEX.get(n) or next((v for k, v in COLOUR_HEX.items() if k in n), "")


def bullets(p: Product) -> list[str]:
    """v24.71: 3-5 short feature lines for the product page, taken from the real description text (nothing invented)."""
    import re
    parts = [x.strip(" -*.") for x in re.split(r"[\n]+|(?<=[.!?])\s+", p.description or "") if len(x.strip(" -*.")) > 8]
    return [x[:110] for x in parts[:5]]


def _item(p: Product) -> dict:
    d = {"id": p.id, "title": p.title, "price_usd": str(money(p.selling_price)), "image": p.image_url, "category": p.category or "",
         "description": (p.description or "")[:600], "stock": min(int(p.stock), 20)}
    if p.kind == "pod":
        d["bullets"] = bullets(p)
        d["delivery"] = "Made to order. Usually ships in 2-5 business days, delivery 5-12 business days (US)."
    if p.kind == "affiliate":  # no cart for these: the page shows "Buy at <merchant>" and opens our tracked /shop/go link
        d.update({"affiliate": True, "merchant": p.merchant or "partner", "go": f"/shop/go/{p.id}"})
    return d


SIZE_ORDER = ["XXS", "XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL", "5XL"]
OPT_NAMES = {"tshirt": ("Colour", "Size"), "hoodie": ("Colour", "Size"), "tote": ("Colour", "Size"), "phone_case": ("Finish", "Phone model"), "mug": ("Style", "Size")}


def _base_title(t: str) -> str:
    """'Plant Parent - T-shirt - Plant Parent - T-shirt / Olive / XS' -> 'Plant Parent - T-shirt' (the supplier repeats the product title in the variant name)."""
    base = t.split(" / ")[0].strip()
    parts = base.split(" - ")
    if len(parts) % 2 == 0 and parts[: len(parts) // 2] == parts[len(parts) // 2:]:
        base = " - ".join(parts[: len(parts) // 2])
    return base


def group_variants(rows: list[tuple[Product, dict]], db: Session) -> list[dict]:
    """v24.61: a POD design arrives from the supplier as one product per colour x size. The shop shows ONE card per design (one supplier product) with a colour
    and size chooser; every variant keeps its own id, price and stock for the cart. Other products are untouched."""
    from . import pod_publish as PP
    out: list[dict] = []
    groups: dict[tuple, dict] = {}
    for p, item in rows:
        if p.kind != "pod" or not p.supplier_product_id or " / " not in p.title:
            out.append(item)
            continue
        key = (p.supplier_connection_id, str(p.supplier_product_id).split(":")[0])  # v24.70: Printful/Printify ids are '<product>:<variant>'
        g = groups.get(key)
        opts = [x.strip() for x in p.title.split(" / ")[1:]]
        v = {"id": p.id, "a": opts[0] if opts else "", "b": opts[1] if len(opts) > 1 else "", "price_usd": item["price_usd"], "stock": item["stock"]}
        hx = colour_hex(v["a"]) if PP.ptype_of(p) in ("tshirt", "hoodie", "tote") and "/shop/mockup/" in (p.image_url or "") else ""
        if hx:
            v["img"] = p.image_url.split("?")[0] + "?c=" + hx  # the drawn picture in the colour the buyer picks
        if g is None:
            g = dict(item)
            g["title"] = _base_title(p.title)
            g["variants"] = []
            g["_t"] = PP.ptype_of(p) or ""
            groups[key] = g
            out.append(g)
        else:
            g["reviews"] = g.get("reviews", 0) + item.get("reviews", 0)
        g["variants"].append(v)
    for g in groups.values():
        vs = g["variants"]
        colours = list(dict.fromkeys(v["a"] for v in vs))
        vs.sort(key=lambda v: (colours.index(v["a"]), SIZE_ORDER.index(v["b"]) if v["b"] in SIZE_ORDER else 99, v["b"]))
        names = OPT_NAMES.get(g.pop("_t"), ("Option", "Size"))
        g["opt_names"] = list(names[: 2 if any(v["b"] for v in vs) else 1])
        g["price_usd"] = str(min(Decimal(v["price_usd"]) for v in vs))
        g["stock"] = max(v["stock"] for v in vs)
        g["id"] = vs[0]["id"]
        if len(vs) < 2:
            g.pop("variants")
            g.pop("opt_names")
    return out


def products(db: Session, biz: str = "") -> list[dict]:
    biz = biz if biz in ("affiliate", "pod", "dropship", "shop", "content") else ""
    hit = _cache.get("products:" + biz)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]  # type: ignore[return-value]
    from . import support
    rt_ = support.ratings(db)
    q = BZ.filter_products(db, sellable(db), biz)  # only products of businesses that are ON (a dedicated website: only its own business)
    rows = [(p, {**_item(p), "rating": rt_.get(p.id, (0, 0))[0], "reviews": rt_.get(p.id, (0, 0))[1]}) for p in q.order_by(Product.listed_at.desc(), Product.id.desc()).limit(3000).all()]
    rows = group_variants(rows, db)[:300]
    _cache["products:" + biz] = (time.monotonic(), rows)
    return rows


def shipping_usd(db: Session, lines, flat: Decimal) -> Decimal:
    """v24.52: POD items ship by their own type (a mug costs more to post than a sticker): the dearest item in full, every further piece at 40%.
    Other products keep the flat fee (once). With pod_ship_mode = free the POD items add nothing (the estimate is already in their price)."""
    from . import pod_publish as PP
    pod, other = [], False
    for p, qty in lines:
        t = PP.ptype_of(p)
        if t:
            pod += [PP.ship_estimate(db, t)] * qty
        else:
            other = True
    fee = Decimal("0")
    if pod and PP.ship_mode(db) != "free":
        pod.sort(reverse=True)
        fee = pod[0] + sum(pod[1:], Decimal("0")) * Decimal("0.4")
    if other or not pod:
        fee += flat
    return money(fee)


# ---- pricing an order ----------------------------------------------------------------------------
def quote(db: Session, lines, currency: str = "") -> dict:
    """lines = [{id, qty}] from the browser. Prices are taken from the database (USD) and converted. Raises ValueError (customer-safe text)."""
    if MODE.is_affiliate(db):
        raise ValueError("Is dukaan mein checkout nahi hai. Product ke 'Buy at ...' button se seedha merchant ki site par jao.")
    if not isinstance(lines, list) or not lines:
        raise ValueError("Cart khali hai.")
    if len(lines) > MAX_LINES:
        raise ValueError("Cart mein bahut zyada items hain.")
    merged: dict[int, int] = {}
    for ln in lines:
        try:
            pid, qty = int(ln.get("id")), int(ln.get("qty", 1))
        except (TypeError, ValueError, AttributeError):
            raise ValueError("Cart ka item samajh nahi aaya.")
        if qty < 1 or qty > MAX_QTY:
            raise ValueError(f"Ek item ki quantity 1 se {MAX_QTY} ke beech honi chahiye.")
        merged[pid] = merged.get(pid, 0) + qty
    cur = pick_currency(db, currency)
    out, sub_usd, sub = [], Decimal("0"), Decimal("0")
    for pid, qty in merged.items():
        p = sellable(db).filter(Product.id == pid).first()
        if p is None:
            raise ValueError("Cart ka ek item ab available nahi hai. Cart refresh karo.")
        if p.kind == "affiliate":
            raise ValueError("Ye product partner site par kharida jata hai, cart mein nahi aata.")
        if qty > int(p.stock):
            raise ValueError(f"'{p.title}' ke sirf {int(p.stock)} piece bache hain.")
        out.append((p, qty))
        sub_usd += money(p.selling_price) * qty
        sub += fx.from_usd(db, p.selling_price, cur) * qty
    flat, free_over = money(get(db, "shop_ship_flat") or 0), money(get(db, "shop_free_over") or 0)
    ship_usd = shipping_usd(db, out, flat)
    if free_over > 0 and sub_usd >= free_over:
        ship_usd = Decimal("0")
    ship = fx.from_usd(db, ship_usd, cur)
    return {"lines": out, "currency": cur, "symbol": symbol(cur), "rate": fx.rate(db, cur), "sub_usd": money(sub_usd), "ship_usd": money(ship_usd),
            "total_usd": money(sub_usd + ship_usd), "subtotal": money(sub), "shipping": money(ship), "total": money(sub + ship)}


def quote_public(q: dict) -> dict:
    return {"currency": q["currency"], "symbol": q["symbol"], "subtotal": str(q["subtotal"]), "shipping": str(q["shipping"]), "total": str(q["total"])}


# ---- creating and paying ---------------------------------------------------------------------------
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
_hits: dict[str, list[float]] = {}


def rate_limited(who: str, per_minute: int = 8) -> bool:
    now = time.monotonic()
    hits = [t for t in _hits.get(who, []) if now - t < 60]
    hits.append(now)
    _hits[who] = hits
    if len(_hits) > 5000:  # forget old visitors
        for k in [k for k, v in _hits.items() if not v or now - v[-1] > 60]:
            _hits.pop(k, None)
    return len(hits) > per_minute


def _clean(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def number(so: ShopOrder) -> str:
    return f"W{1000 + so.id}"


def create_order(db: Session, data: dict, *, redirect_base: str = "") -> tuple[ShopOrder, dict]:
    """Validate, price on the server, prepare the chosen payment. Returns (order, payment info). Raises ValueError with a customer-safe message."""
    if get(db, "shop_on").lower() in ("false", "0", "no", "off"):
        raise ValueError("Dukaan abhi band hai. Thodi der baad aana.")
    q = quote(db, data.get("items"), str(data.get("currency", "")))
    name, email, phone = _clean(data.get("name"), 120), _clean(data.get("email"), 254).lower(), _clean(data.get("phone"), 30)
    a1, a2, city = _clean(data.get("address1"), 200), _clean(data.get("address2"), 200), _clean(data.get("city"), 100)
    state, zipc, cc = _clean(data.get("state"), 100), _clean(data.get("zip"), 20), _clean(data.get("country"), 2).upper()
    if len(name) < 2 or not a1 or not city or not zipc:
        raise ValueError("Naam, address, city aur pin/zip code bharo.")
    if not _EMAIL.match(email):
        raise ValueError("Email sahi nahi lag raha.")
    if len(re.sub(r"\D", "", phone)) < 7:
        raise ValueError("Phone number sahi daalo (delivery ke liye zaroori hai).")
    if cc not in [c.strip().upper() for c in get(db, "shop_countries").split(",") if c.strip()]:
        raise ValueError("Is desh mein abhi delivery nahi hai.")
    method = str(data.get("method") or payments.enabled(db)[0])
    items = [{"id": p.id, "title": p.title, "qty": n, "price": str(money(p.selling_price)), "store_product_id": p.store_product_id, "sku": p.sku} for p, n in q["lines"]]
    so = ShopOrder(token=secrets.token_urlsafe(16), pay_mode=method, customer_name=name, email=email, phone=phone, address1=a1, address2=a2,
                   city=city, state=state, zip_code=zipc, country_code=cc, items_json=json.dumps(items), subtotal=q["subtotal"], shipping=q["shipping"],
                   total=q["total"], currency=q["currency"], total_usd=q["total_usd"], fx_rate=q["rate"])
    db.add(so)
    db.flush()
    try:
        pay = payments.prepare(db, so, method, redirect_url=f"{redirect_base}/#track={so.token}" if redirect_base else "")
    except ValueError:
        db.rollback()
        raise
    so.pay_data = json.dumps(pay)
    db.flush()
    return so, pay


def mark_paid(db: Session, rt, so: ShopOrder, payment_id: str = "", by: str = "payment") -> tuple[Order | None, str]:
    """Pending -> paid -> a normal engine Order. Safe to call twice (webhook + browser both arrive): the second call does nothing."""
    from . import orders as O
    if so.status in ("cancelled", "refunded"):
        return None, "Ye order cancel/refund ho chuka hai."
    if so.status == "paid" and so.engine_order_id:
        return db.get(Order, so.engine_order_id), "already paid"
    items = json.loads(so.items_json or "[]")
    norm = NormalizedOrder(
        store_order_id=f"web-{so.id}", number=number(so), status="paid", paid=True, customer_name=so.customer_name, email=so.email, phone=so.phone,
        address1=so.address1, address2=so.address2, city=so.city, state=so.state, zip_code=so.zip_code, country_code=so.country_code,
        country=so.country_code, total=so.total_usd, currency="USD",  # the engine always works in USD
        items=[NormalizedItem(store_product_id=i.get("store_product_id", ""), sku=i.get("sku", ""), title=i["title"], quantity=int(i["qty"]), unit_price=Decimal(i["price"])) for i in items])
    order, _created, reason = O.intake(db, norm, source="website")
    if order is None:
        return None, reason
    so.status, so.payment_id, so.engine_order_id = "paid", (payment_id or by)[:128], order.id
    db.flush()
    try:
        rt.alert(db, level="info", source="website", message=f"Website order {number(so)} paid: {so.total} {so.currency} ({len(items)} item)", order_id=order.id)
    except Exception:
        pass
    _confirm_email(db, so)
    return order, "ok"


def _confirm_email(db: Session, so: ShopOrder) -> None:
    """Customer gets a short receipt from YOUR mailbox, only if you connected one and turned customer emails on."""
    try:
        from . import mailer
        if not (mailer.configured(db) and mailer.customer_enabled(db)):
            return
        name = get(db, "shop_name")
        body = (f"Hi {so.customer_name},\n\nAapka order {number(so)} mil gaya hai aur payment confirm ho gayi ({so.total} {so.currency}).\n"
                f"Hum ab aapka saman bhej rahe hain. Status dekhne ke liye track page par order number {number(so)} aur apna email daalo.\n\nShukriya,\n{name}")
        mailer.send_logged(db, so.email, f"{name}: order {number(so)} confirmed", body, "system")
    except Exception:
        pass


def cancel(db: Session, so: ShopOrder) -> bool:
    if so.status != "pending":
        return False
    so.status = "cancelled"
    db.flush()
    return True


def refund(db: Session, rt, so: ShopOrder) -> tuple[bool, str]:
    """Paid website order -> refunded. Also stops the engine order if the supplier has not been paid yet."""
    from . import orders as O
    if so.status != "paid":
        return False, "Sirf paid order ka refund ho sakta hai."
    ok, msg = payments.refund(db, so)
    if not ok:
        return False, msg
    so.status = "refunded"
    note = ""
    if so.engine_order_id:
        res = O.cancel(db, rt, so.engine_order_id, actor="refund")
        if res.get("supplier_order_placed"):
            note = " CJ par order pehle hi lag chuka hai: CJ dashboard se bhi cancel karo."
        elif res.get("outcome") == "not_cancellable":
            note = " Order pehle hi ship ho chuka hai, supplier ko nahi roka ja sakta."
    db.flush()
    return True, msg + note


def subscribe(db: Session, email: str) -> bool:
    email = _clean(email, 254).lower()
    if not _EMAIL.match(email):
        return False
    s = db.query(Subscriber).filter(Subscriber.email == email).first()
    if s is None:
        db.add(Subscriber(email=email))
    else:
        s.unsubscribed = False  # signing up again is a fresh yes
    db.flush()
    return True


def track(db: Session, number_or_token: str, email: str = "") -> dict | None:
    """Customer-facing status. Found by the secret token, or by order number + the e-mail used on the order."""
    q = db.query(ShopOrder)
    key = (number_or_token or "").strip()
    so = q.filter(ShopOrder.token == key).first()
    if so is None and re.fullmatch(r"[Ww]\d{4,}", key) and email:
        cand = q.filter(ShopOrder.id == int(key[1:]) - 1000).first()
        if cand and cand.email == email.strip().lower():
            so = cand
    if so is None:
        return None
    stage = {"pending": "Payment ka intezar", "cancelled": "Cancelled", "refunded": "Refund ho gaya"}.get(so.status, "Order mil gaya")
    out = {"number": number(so), "status": so.status, "total": str(so.total), "currency": so.currency, "symbol": symbol(so.currency), "stage": stage,
           "tracking": [], "token": so.token, "method": so.pay_mode}
    if so.status == "pending":
        out["pay"] = json.loads(so.pay_data or "{}")
    if so.engine_order_id and so.status == "paid":
        o = db.get(Order, so.engine_order_id)
        if o is not None:
            out["stage"] = {"shipped": "Bhej diya gaya", "delivered": "Deliver ho gaya", "submitted_to_supplier": "Supplier ko bhej diya", "supplier_confirmed": "Supplier ne confirm kiya"}.get(o.status, "Taiyari chal rahi hai")
            out["tracking"] = [{"status": t.status, "number": t.tracking_number, "carrier": t.carrier, "when": t.created_at.isoformat()} for t in o.tracking]
    return out


def publish_to_website(db: Session, p: Product) -> bool:
    """Make a product visible on the website (the website is the store: no external listing needed)."""
    if Decimal(p.selling_price) <= 0:
        return False
    if not p.store_product_id or p.store_product_id.startswith("draft-"):
        p.store_product_id = f"web-{p.id}"
    from ..db import utcnow
    p.listing_status, p.listed_at = "listed", p.listed_at or utcnow()
    db.flush()
    drop_cache()
    return True


# ---- background watcher (runs every 2 minutes inside the scheduler) --------------------------------
def watch(db: Session, rt) -> dict:
    """Cancels orders nobody paid for in 48 h, keeps exchange rates fresh, checks the CJ wallet."""
    from datetime import timedelta
    from ..db import utcnow
    res = {"paid": 0, "expired": 0}
    for so in db.query(ShopOrder).filter(ShopOrder.status == "pending", ShopOrder.created_at < utcnow() - timedelta(hours=48)).all():
        so.status = "cancelled"
        res["expired"] += 1
    fx.refresh_if_due(db, 12)
    from . import support
    late = support.overdue(db, 24)
    if late:
        rt.alert(db, level="warning", source="support", message=f"{late} customer ticket 24 ghante se zyada se unanswered hai. Support page dekho.", dedupe_key="tickets-overdue", dedupe_hours=12)
    res["overdue"] = late
    db.flush()
    return res
