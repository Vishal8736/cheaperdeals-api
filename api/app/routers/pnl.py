"""Money page (v24.12, merges the old /finance + /pnl pages): per-business profit & loss (tab "business", the
default), the Shop order ledger with refunds/fees/invoice-ready drill-down (tab "orders"), and business/invoice
settings (tab "settings", replacing the old /finance business-details form)."""
from __future__ import annotations

import csv
import io
from datetime import datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from ..models import Expense
from ..security import require_login, verify_csrf
from ..services import finance as FIN
from ..services import pnl as P
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])
RANGES = {"7": 7, "30": 30, "90": 90, "365": 365, "all": None}
TABS = ("business", "orders", "settings")


@router.get("/pnl", response_class=HTMLResponse)
def pnl_page(request: Request, tab: str = "business", days: str = "30", db: Session = Depends(get_db)):
    tab = tab if tab in TABS else "business"
    days = days if days in RANGES else "30"
    ctx = {"tab": tab, "days": days, "ranges": list(RANGES), "expense_biz": P.EXPENSE_BIZ}
    if tab == "orders":
        ctx["ledger"] = P.order_ledger(db)
    elif tab == "settings":
        ctx["b"] = FIN.business(db)
    else:
        ctx["s"] = P.summary(db, RANGES[days])
        ctx["expenses"] = db.query(Expense).order_by(Expense.occurred_at.desc()).limit(60).all()
        ctx["cats"] = P.CATEGORIES
    return page(request, db, "pnl.html", **ctx)


@router.get("/pnl.csv")
def pnl_csv(days: str = "30", db: Session = Depends(get_db)):
    days = days if days in RANGES else "30"
    return Response(P.to_csv(db, RANGES[days]), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="pnl-{days}.csv"'})


@router.get("/pnl/orders.csv")
def pnl_orders_csv(db: Session = Depends(get_db)):
    r = P.order_ledger(db, months=120)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["order", "date", "status", "revenue", "refund", "product_cost", "supplier_refund", "shipping", "fees", "net_profit"])
    for x in sorted(r["rows"], key=lambda z: z["order"].id):
        o = x["order"]
        w.writerow([o.store_order_number, o.created_at.date().isoformat(), o.status, x["revenue"], x["refund"], x["cost"], x["supplier_refund"], x["ship"], x["fee"], x["net"]])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="aio-shop-orders-profit.csv"'})


@router.post("/pnl/expense", dependencies=[Depends(verify_csrf)])
def add_expense(request: Request, amount: str = Form(...), biz: str = Form(""), category: str = Form("other"), note: str = Form(""), on: str = Form(""), db: Session = Depends(get_db)):
    try:
        v = Decimal(amount.strip()).quantize(Decimal("0.01"))
        when = datetime.fromisoformat(on) if on.strip() else None
    except (InvalidOperation, ValueError):
        flash(request, "bad", "Amount (USD) ya tareekh (YYYY-MM-DD) sahi nahi hai.")
        return back("/pnl")
    if not (Decimal("0.01") <= v <= Decimal("1000000")) or biz not in P.EXPENSE_BIZ:
        flash(request, "bad", "Amount 0.01 se zyada chahiye aur business sahi chuno.")
        return back("/pnl")
    e = Expense(biz=biz, category=category if category in P.CATEGORIES else "other", amount_usd=v, note=" ".join(note.split())[:200])
    if when:
        e.occurred_at = when
    db.add(e)
    db.commit()
    flash(request, "ok", "Kharcha jud gaya.")
    return back("/pnl")


@router.post("/pnl/expense/{eid}/delete", dependencies=[Depends(verify_csrf)])
def del_expense(eid: int, request: Request, db: Session = Depends(get_db)):
    e = db.get(Expense, eid)
    if e is None:
        raise HTTPException(404)
    db.delete(e)
    db.commit()
    return back("/pnl")


@router.post("/pnl/business", dependencies=[Depends(verify_csrf)])
async def pnl_business(request: Request, db: Session = Depends(get_db)):
    errs = FIN.save_business(db, {k: str(v) for k, v in (await request.form()).items()})
    if errs:
        flash(request, "error", "; ".join(errs))
    else:
        db.commit()
        flash(request, "ok", "Business details saved.")
    return back("/pnl?tab=settings")
