"""POD Manager (v24.53): one agent that watches the whole print-on-demand business - margin and profit of every POD product, what sells and what does not,
failed listings, shipping, the design stock - and fixes the one thing that is safe to fix by itself: a price that is too low.

It never touches a product you priced by hand (manual_override), never lowers a price, and never raises one by more than 50% at a time. Everything it
changes is written to the live feed and to the product's price history."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_UP, Decimal

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Design, Order, OrderItem, PodItem, PriceHistory, Product
from . import finance as FIN
from . import pod_publish as PP
from . import settings_service as S
from .agents import event
from .orders import effective_min_margin

ZERO = Decimal("0")
STALE_DAYS = 14
MAX_RAISE = Decimal("1.5")


def _d(v) -> Decimal:
    try:
        return Decimal(str(v))
    except Exception:
        return ZERO


def _q(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"))


def fee_pct(db: Session) -> Decimal:
    return _d(FIN.business(db)["payment_fee_pct"])


def target_price(db: Session, p: Product) -> Decimal:
    """Lowest price that gives the minimum margin after the payment fee (+3 points of room), ending in .99."""
    need = effective_min_margin(db, p) + Decimal("3")
    keep = (Decimal("100") - need - fee_pct(db)) / 100  # share of the price that must be left after margin and fee
    if keep <= Decimal("0.05"):
        keep = Decimal("0.05")
    raw = _d(p.supplier_price) / keep
    return (raw.to_integral_value(rounding=ROUND_UP) - Decimal("0.01")).quantize(Decimal("0.01"))


def born(p: Product):
    """When the product went on sale (Product has no created_at): listed_at, else when the Playbook first saw it, else its last update."""
    return getattr(p, "listed_at", None) or getattr(p, "playbook_since", None) or getattr(p, "updated_at", None)


def product_row(db: Session, p: Product, fee: Decimal, sold: dict) -> dict:
    price, cost = _d(p.selling_price), _d(p.supplier_price)
    t = PP.ptype_of(p)
    net = price - cost - _q(price * fee / 100)
    margin = (net / price * 100) if price > 0 else Decimal("-100")
    floor = effective_min_margin(db, p)
    qty, rev, profit = sold.get(p.id, (0, ZERO, ZERO))
    if cost <= 0:
        flag = "no_cost"
    elif net <= 0:
        flag = "loss"
    elif margin < floor:
        flag = "low"
    else:
        flag = "ok"
    return {"id": p.id, "title": p.title, "ptype": t, "price": price, "cost": cost, "net": _q(net), "margin": _q(margin), "floor": floor, "flag": flag,
            "manual": bool(p.manual_override), "sold": qty, "revenue": _q(rev), "profit": _q(profit), "age_days": (utcnow() - born(p)).days if born(p) else 0}


def sales(db: Session, days: int = 30) -> dict:
    """product id -> (units, revenue, profit) over the last N days; the profit uses the cost frozen on the order line and the payment fee, shipping is per order (see Money)."""
    since = utcnow() - timedelta(days=days)
    fee = fee_pct(db)
    out: dict = defaultdict(lambda: (0, ZERO, ZERO))
    q = (db.query(OrderItem).join(Order, Order.id == OrderItem.order_id).join(Product, Product.id == OrderItem.product_id)
         .filter(Product.kind == "pod", Order.status != "cancelled", Order.created_at >= since))
    for it in q.all():
        rev = _d(it.unit_price) * it.quantity
        prof = rev - _d(it.unit_cost) * it.quantity - _q(rev * fee / 100)
        n, r, pr = out[it.product_id]
        out[it.product_id] = (n + it.quantity, r + rev, pr + prof)
    return out


def audit(db: Session, days: int = 30) -> dict:
    fee = fee_pct(db)
    sold = sales(db, days)
    prods = db.query(Product).filter(Product.kind == "pod").order_by(Product.id).all()
    rows = [product_row(db, p, fee, sold) for p in prods if p.listing_status == "listed"]
    by_type: dict[str, dict] = {}
    for r in rows:
        b = by_type.setdefault(r["ptype"] or "other", {"listed": 0, "sold": 0, "revenue": ZERO, "profit": ZERO, "margin_sum": ZERO, "bad": 0})
        b["listed"] += 1
        b["sold"] += r["sold"]
        b["revenue"] += r["revenue"]
        b["profit"] += r["profit"]
        b["margin_sum"] += r["margin"]
        b["bad"] += 1 if r["flag"] != "ok" else 0
    for b in by_type.values():
        b["avg_margin"] = _q(b["margin_sum"] / b["listed"]) if b["listed"] else ZERO
    errs: dict[str, int] = defaultdict(int)
    for it in db.query(PodItem).filter(PodItem.status == "error").all():
        errs[(it.error or "unknown")[:70]] += 1
    cutoff = utcnow() - timedelta(hours=2)
    stuck = db.query(PodItem).filter(PodItem.status == "pending", PodItem.created_at < cutoff).count()
    stale = [r for r in rows if r["sold"] == 0 and r["age_days"] >= STALE_DAYS]
    day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    tot_rev = sum((r["revenue"] for r in rows), ZERO)
    tot_profit = sum((r["profit"] for r in rows), ZERO)
    a = {"days": days, "rows": rows, "by_type": by_type, "errors": dict(errs), "stuck": stuck, "stale": len(stale), "revenue": _q(tot_rev), "profit": _q(tot_profit),
         "units": sum(r["sold"] for r in rows), "bad": [r for r in rows if r["flag"] != "ok"], "designs": db.query(Design).count(),
         "made_today": db.query(Design).filter(Design.created_at >= day).count(), "fee_pct": fee, "ship_mode": PP.ship_mode(db)}
    a["advice"] = advice(a)
    return a


def advice(a: dict) -> list[str]:
    out = []
    loss = [r for r in a["bad"] if r["flag"] == "loss"]
    low = [r for r in a["bad"] if r["flag"] == "low"]
    nocost = [r for r in a["bad"] if r["flag"] == "no_cost"]
    if loss:
        out.append(f"{len(loss)} product ghate mein bik rahe hain (kharcha > keemat). Inki keemat badhao ya band karo.")
    if low:
        out.append(f"{len(low)} product ka margin minimum se kam hai.")
    if nocost:
        out.append(f"{len(nocost)} product ka supplier cost 0 hai, unka asli profit nahi nikal sakta (POD page se dobara list karo).")
    if a["errors"]:
        top = max(a["errors"].items(), key=lambda kv: kv[1])
        out.append(f"{sum(a['errors'].values())} listing fail hui hain. Sabse zyada: \"{top[0]}\" ({top[1]} baar).")
    if a["stuck"]:
        out.append(f"{a['stuck']} listing 2 ghante se pending hai, supplier jawab nahi de raha.")
    if a["stale"]:
        out.append(f"{a['stale']} product {STALE_DAYS}+ din se listed hain par ek bhi bikri nahi. Naye designs/niche try karo.")
    sellers = [(t, b) for t, b in a["by_type"].items() if b["sold"] > 0]
    if sellers:
        best = max(sellers, key=lambda x: x[1]["profit"])
        out.append(f"Sabse zyada profit: {best[0]} ({best[1]['profit']} USD, {best[1]['sold']} bikre).")
    if a["ship_mode"] == "free" and sellers:
        out.append("Free shipping ON hai: shipping keemat mein shamil hai, margin dhyan se dekhte raho.")
    if not a["rows"]:
        out.append("Abhi koi POD product store par listed nahi hai.")
    return out


def autofix_prices(db: Session, a: dict) -> int:
    """Raise (never lower) the price of low/loss products to the minimum-margin price. Skips hand-priced products and anything with no known cost."""
    n = 0
    for r in a["bad"]:
        if r["flag"] not in ("low", "loss") or r["manual"]:
            continue
        p = db.get(Product, r["id"])
        if not p or _d(p.supplier_price) <= 0:
            continue
        new = target_price(db, p)
        old = _d(p.selling_price)
        new = min(new, _q(old * MAX_RAISE)) if old > 0 else new
        if new <= old:
            continue
        p.selling_price = new
        db.add(PriceHistory(product_id=p.id, supplier_price=p.supplier_price, selling_price=new))
        event(db, "podmgr", f"Keemat badhayi: '{p.title[:50]}' {old} -> {new} (margin {r['margin']}% tha, minimum {r['floor']}%).", "ok")
        n += 1
    return n


def run(db: Session, rt=None, cfg=None) -> dict:
    if S.get_bool(db, "paused"):
        return {"paused": True}
    a = audit(db)
    fixed = autofix_prices(db, a) if S.get(db, "pod_mgr_autofix", "1") not in ("0", "false") else 0
    if fixed:
        a = audit(db)
    summary = {"at": utcnow().isoformat(timespec="seconds"), "listed": len(a["rows"]), "units": a["units"], "revenue": str(a["revenue"]), "profit": str(a["profit"]),
               "bad": len(a["bad"]), "errors": sum(a["errors"].values()), "fixed": fixed, "advice": a["advice"][:6]}
    prev = S.get(db, "pod_mgr_report", "")
    S.set_value(db, "pod_mgr_report", json.dumps(summary))
    line = f"POD report: {summary['listed']} product listed, {summary['units']} bikre (30 din), profit {summary['profit']} USD, {summary['bad']} mein margin dikkat, {summary['errors']} listing fail."
    try:
        old = json.loads(prev) if prev else {}
    except Exception:
        old = {}
    if {k: old.get(k) for k in ("listed", "units", "bad", "errors")} != {k: summary[k] for k in ("listed", "units", "bad", "errors")} or fixed:
        event(db, "podmgr", line, "warn" if summary["bad"] or summary["errors"] else "ok")
    return {**summary, "advice_n": len(a["advice"])}
