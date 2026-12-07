"""Profit and loss, one number per business (v24.12 merge of the old /finance + /pnl pages into Money).

Before this merge there were two separate "real profit" numbers that never agreed: /finance covered Shop
(dropship+pod) orders only - refunds, payment-gateway fees, per-order drill-down, invoice - but knew nothing
about affiliate/ebook revenue or the Expense rows you enter; /pnl covered all 4 businesses plus your expenses,
but never subtracted a refund or a gateway fee from anyone's profit. Now there is one number per business here.

Shop (dropship + pod) is one combined row, not two: they have shared one cart/checkout since v24.11, so an
order can mix a dropship item with a POD item, and splitting shipping/refunds per sub-business would double-count
them for any order that does. Affiliate and Ebook stay separate rows - they never share a transaction record, so
there's no such risk, and keeping them apart is more useful (a commission and a book sale are different things).

Revenue is real-records-only: network commissions (Earning), paid Shop orders (OrderItem), paid ebook orders and
outside-checkout sales (ExtSale). Costs are the supplier cost frozen on each order item, the shipping cost on the
order, refunds/supplier-refunds on the order (Shop only - there is no return flow for affiliate/ebook), the
payment-gateway fee % (Shop only, from Money > Settings), and the Expense rows YOU enter. An item with unknown
supplier cost is counted and shown as 'cost unknown'. Tax/GST and ad spend you did not enter are still NOT
included."""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import CANCELLED, Earning, EbookOrder, Expense, ExtSale, Order, OrderItem, Product, ReturnCase
from . import finance as FIN

ZERO = Decimal("0")
CATEGORIES = ("domain", "ads", "tools", "ai", "hosting", "other")
ACTIVE_COST = ("submitted_to_supplier", "supplier_confirmed", "shipped")  # supplier has been paid, customer has not got it yet
EXPENSE_BIZ = {"": "Shared (sabka)", "shop": "Shop (Dropship + POD)", "affiliate": "Affiliate", "ebook": "Ebook"}
ROW_ZERO = {"revenue": ZERO, "pending": ZERO, "cogs": ZERO, "unknown": 0, "refund": ZERO, "supplier_refund": ZERO, "fee": ZERO}


def _d(v) -> Decimal:
    return Decimal(v or 0)


def _q(v) -> Decimal:
    return Decimal(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _since(days: int | None):
    return utcnow() - timedelta(days=days) if days else None


def affiliate(db: Session, since) -> dict:
    q = db.query(Earning.status, func.coalesce(func.sum(Earning.amount_usd), 0)).filter(Earning.amount_usd.isnot(None))
    if since:
        q = q.filter(Earning.occurred_at >= since)
    by = {s: _d(v) for s, v in q.group_by(Earning.status).all()}
    return {**ROW_ZERO, "revenue": by.get("approved", ZERO) + by.get("paid", ZERO), "pending": by.get("pending", ZERO)}


def refunds_by_order(db: Session) -> dict:
    out: dict = defaultdict(lambda: (ZERO, ZERO))
    for r in db.query(ReturnCase).filter(ReturnCase.status == "refunded"):
        a, b = out[r.order_id]
        out[r.order_id] = (a + _d(r.refund_usd), b + _d(r.supplier_refund_usd))
    return out


def shop(db: Session, since, fee_pct: Decimal, refunds: dict) -> dict:
    """Dropship + POD: one business since v24.11 (they share one cart/checkout), so shipping, refunds and the
    payment-gateway fee are counted once per order here - counting them separately per sub-business would double
    them for any order that mixes a dropship item with a POD item."""
    q = (db.query(OrderItem, Order).join(Order, Order.id == OrderItem.order_id).join(Product, Product.id == OrderItem.product_id)
         .filter(Order.status != CANCELLED, Product.kind != "affiliate"))
    if since:
        q = q.filter(Order.created_at >= since)
    rev = cogs = ship = refund = supplier_refund = ZERO
    unknown = 0
    seen = set()
    for it, o in q.all():
        rev += _d(it.unit_price) * it.quantity
        if _d(it.unit_cost) > 0:
            cogs += _d(it.unit_cost) * it.quantity
        else:
            unknown += 1
        if o.id not in seen:  # shipping and refunds are per order: count once
            seen.add(o.id)
            ship += _d(o.ship_cost_usd)
            ref, sref = refunds.get(o.id, (ZERO, ZERO))
            refund += ref
            supplier_refund += sref
    fee = _q(rev * fee_pct / 100) if rev else ZERO
    return {"revenue": rev, "pending": ZERO, "cogs": cogs + ship, "unknown": unknown, "refund": refund, "supplier_refund": supplier_refund, "fee": fee}


def ebook(db: Session, since) -> dict:
    q = db.query(func.coalesce(func.sum(EbookOrder.total_usd), 0)).filter(EbookOrder.status == "paid")
    x = db.query(func.coalesce(func.sum(ExtSale.amount_usd), 0)).filter(ExtSale.refunded.is_(False))
    if since:
        q, x = q.filter(EbookOrder.paid_at >= since), x.filter(ExtSale.occurred_at >= since)
    return {**ROW_ZERO, "revenue": _d(q.scalar()) + _d(x.scalar())}


def expenses_for(db: Session, keys: tuple[str, ...], since) -> Decimal:
    q = db.query(func.coalesce(func.sum(Expense.amount_usd), 0)).filter(Expense.biz.in_(keys))
    if since:
        q = q.filter(Expense.occurred_at >= since)
    return _d(q.scalar())


def summary(db: Session, days: int | None = 30) -> dict:
    since = _since(days)
    fee_pct = _d(FIN.business(db)["payment_fee_pct"])
    refunds = refunds_by_order(db)
    sh = shop(db, since, fee_pct, refunds)
    sh["expenses"] = expenses_for(db, ("shop", "pod", "dropship"), since)  # "pod"/"dropship" = expenses tagged before v24.12
    sh["profit"] = sh["revenue"] - sh["cogs"] - sh["fee"] - sh["refund"] + sh["supplier_refund"] - sh["expenses"]
    af = affiliate(db, since)
    af["expenses"] = expenses_for(db, ("affiliate",), since)
    af["profit"] = af["revenue"] - af["cogs"] - af["expenses"]
    eb = ebook(db, since)
    eb["expenses"] = expenses_for(db, ("ebook",), since)
    eb["profit"] = eb["revenue"] - eb["cogs"] - eb["expenses"]
    rows = [{"key": "shop", "label": "Shop (Dropship + POD)", **sh},
            {"key": "affiliate", "label": "Affiliate", **af},
            {"key": "ebook", "label": "Ebook", **eb}]
    shared = expenses_for(db, ("",), since)
    tot = {k: sum((r[k] for r in rows), ZERO) for k in ("revenue", "pending", "cogs", "expenses", "profit", "refund", "supplier_refund", "fee")}
    tot["expenses"] += shared
    tot["profit"] -= shared
    return {"days": days, "rows": rows, "shared": shared, "total": tot, "unknown": sum(r["unknown"] for r in rows)}


def to_csv(db: Session, days: int | None) -> str:
    s = summary(db, days)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["business", "revenue_usd", "pending_usd", "supplier_and_shipping_cost_usd", "refund_usd", "supplier_refund_usd", "payment_fee_usd",
                "expenses_usd", "profit_usd", "items_with_unknown_cost"])
    for r in s["rows"]:
        w.writerow([r["key"], r["revenue"], r["pending"], r["cogs"], r["refund"], r["supplier_refund"], r["fee"], r["expenses"], r["profit"], r["unknown"]])
    w.writerow(["shared_expenses", "", "", "", "", "", "", s["shared"], -s["shared"], ""])
    t = s["total"]
    w.writerow(["TOTAL", t["revenue"], t["pending"], t["cogs"], t["refund"], t["supplier_refund"], t["fee"], t["expenses"], t["profit"], s["unknown"]])
    w.writerow([])
    w.writerow(["expense_date", "business", "category", "amount_usd", "note"])
    q = db.query(Expense).order_by(Expense.occurred_at.desc())
    if days:
        q = q.filter(Expense.occurred_at >= _since(days))
    for e in q.limit(5000).all():
        w.writerow([e.occurred_at.date().isoformat(), e.biz or "shared", e.category, e.amount_usd, e.note])
    return out.getvalue()


# ---- Shop order ledger: per-order drill-down, migrated here from the old /finance page -----
def order_figures(db: Session, o: Order, fee_pct: Decimal, refunds: dict) -> dict:
    cost = ZERO
    for it in o.items:
        unit = _d(it.unit_cost) if _d(it.unit_cost) > 0 else (_d(it.product.supplier_price) if it.product is not None else ZERO)
        cost += unit * it.quantity
    rev = _d(o.total)
    ref, sref = refunds.get(o.id, (ZERO, ZERO))
    fee = _q(rev * fee_pct / 100)
    ship = _d(o.ship_cost_usd)
    net = rev - ref - cost + sref - ship - fee
    return {"order": o, "revenue": rev, "refund": ref, "cost": _q(cost), "supplier_refund": sref, "ship": ship, "fee": fee, "net": _q(net)}


def order_ledger(db: Session, months: int = 6) -> dict:
    """Shop (dropship + pod) orders only - affiliate/ebook never create an Order row, so they can't appear here.
    Unlike summary() above, this always looks at every order ever (months only limits how many are *shown*),
    matching how the old /finance page behaved."""
    fee_pct = _d(FIN.business(db)["payment_fee_pct"])
    refunds = refunds_by_order(db)
    rows = [order_figures(db, o, fee_pct, refunds) for o in db.query(Order).filter(Order.status != CANCELLED).order_by(Order.id)]
    per_month: dict[str, dict] = {}
    tot = {"revenue": ZERO, "refund": ZERO, "cost": ZERO, "supplier_refund": ZERO, "ship": ZERO, "fee": ZERO, "net": ZERO, "orders": 0}
    for r in rows:
        key = r["order"].created_at.strftime("%Y-%m")
        m = per_month.setdefault(key, {"revenue": ZERO, "refund": ZERO, "cost": ZERO, "supplier_refund": ZERO, "ship": ZERO, "fee": ZERO, "net": ZERO, "orders": 0})
        for t in (m, tot):
            for k in ("revenue", "refund", "cost", "supplier_refund", "ship", "fee", "net"):
                t[k] += r[k]
            t["orders"] += 1
    tied = sum((r["cost"] for r in rows if r["order"].status in ACTIVE_COST), ZERO)
    estimated = sum(1 for r in rows if not r["order"].ship_cost_actual and r["ship"] > 0)
    return {"rows": rows[-100:][::-1], "months": sorted(per_month.items(), reverse=True)[:months], "total": tot, "tied_up": _q(tied),
            "margin": (tot["net"] / tot["revenue"] * 100).quantize(Decimal("0.1")) if tot["revenue"] > 0 else ZERO, "ship_estimated": estimated,
            "open_returns": db.query(ReturnCase).filter(ReturnCase.status.in_(["requested", "approved", "received"])).count()}
