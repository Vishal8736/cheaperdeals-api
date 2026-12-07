"""Public JSON API for the ebook website (v21). No login. Prices come from the database; nothing is delivered before payment is confirmed."""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..models import Ebook, EbookOrder
from ..services import ebook_shop as ES
from ..services import payments, shop
from .deps import get_db
from .shop_api import _body, _json, _who

router = APIRouter(prefix="/shop")
log = logging.getLogger("cheapedeal.ebook")
EDGE = "public, max-age=30, s-maxage=120, stale-while-revalidate=600"


@router.get("/ebooks")
def ebooks(request: Request, db: Session = Depends(get_db)):
    return _json({"config": ES.public_config(db), "items": ES.public_items(db)}, request, cache=EDGE)


@router.get("/ebooks/{token}/cover.png")
def cover(token: str, db: Session = Depends(get_db)):
    e = db.query(Ebook).filter(Ebook.token == token, Ebook.status == "listed").first()
    if e is None or not ES.open_(db):
        raise HTTPException(404)
    return Response(e.cover, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.post("/ebook/orders")
async def order(request: Request, db: Session = Depends(get_db)):
    if shop.rate_limited(_who(request) + ":ebook", 6):
        return JSONResponse({"error": "Bahut zyada koshish. Ek minute baad dobara try karo."}, status_code=429)
    data = await _body(request)
    try:
        o, pay = ES.create_order(db, data)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    except RuntimeError as e:
        db.rollback()
        log.warning("ebook payment setup failed: %s", e)
        return JSONResponse({"error": "Payment shuru nahi ho paya. Dusra tarika chuno ya thodi der baad try karo."}, status_code=502)
    if o.pay_mode in ("manual", "upi"):
        try:
            request.app.state.rt.alert(db, level="info", source="ebook", message=f"Naya ebook order {ES.number(o)} ({o.total} {o.currency}, {o.pay_mode}) payment ka intezar kar raha hai. Paisa aate hi Ebook page par 'Mark paid' dabao.",
                                       dedupe_key=f"ebook-new-{o.id}")
        except Exception:
            pass
    return JSONResponse({"number": ES.number(o), "token": o.token, "total": str(o.total), "currency": o.currency, "symbol": shop.symbol(o.currency), "method": o.pay_mode, "pay": pay}, status_code=201)


@router.get("/ebook/orders/{token}")
def order_status(token: str, request: Request, db: Session = Depends(get_db)):
    if shop.rate_limited(_who(request) + ":ebstat", 40):
        return JSONResponse({"error": "Thoda ruko."}, status_code=429)
    o = db.query(EbookOrder).filter(EbookOrder.token == token).first()
    if o is None:
        raise HTTPException(404, "Order nahi mila")
    return ES.status_of(db, o)


@router.post("/ebook/orders/{token}/verify")
async def verify(token: str, request: Request, db: Session = Depends(get_db)):
    """Razorpay payment finished in the browser. We trust only the HMAC signature."""
    if shop.rate_limited(_who(request) + ":ebverify", 12):
        return JSONResponse({"error": "Thoda ruko."}, status_code=429)
    b = await _body(request)
    o = db.query(EbookOrder).filter(EbookOrder.token == token).first()
    if o is None or o.pay_mode != "razorpay" or not o.pay_ref:
        raise HTTPException(404, "Order nahi mila")
    pid, sig = str(b.get("razorpay_payment_id", "")), str(b.get("razorpay_signature", ""))
    if str(b.get("razorpay_order_id", o.pay_ref)) != o.pay_ref or not payments.razorpay_signature_ok(shop.read_secret(db, "razorpay_key_secret_enc"), o.pay_ref, pid, sig):
        return JSONResponse({"error": "Payment verify nahi hui. Agar paisa kat gaya hai to humein batao: order number saath rakho."}, status_code=400)
    ES.mark_paid(db, o, pid)
    db.commit()
    return ES.status_of(db, o)


@router.post("/ebook/orders/{token}/utr")
async def utr(token: str, request: Request, db: Session = Depends(get_db)):
    """UPI: the customer types the bank reference so you can match it. It does NOT unlock the download."""
    if shop.rate_limited(_who(request) + ":ebutr", 10):
        return JSONResponse({"error": "Thoda ruko."}, status_code=429)
    b = await _body(request)
    ref = "".join(ch for ch in str(b.get("utr", "")) if ch.isalnum())[:30]
    o = db.query(EbookOrder).filter(EbookOrder.token == token, EbookOrder.status == "pending").first()
    if o is None or len(ref) < 6:
        return JSONResponse({"error": "UTR / transaction id sahi daalo (kam se kam 6 akshar)."}, status_code=422)
    pay = json.loads(o.pay_data or "{}")
    pay["utr"] = ref
    o.pay_data = json.dumps(pay)
    try:
        request.app.state.rt.alert(db, level="info", source="ebook", message=f"{ES.number(o)}: customer ne UTR {ref} bheja. Bank app mein {o.total} {o.currency} dekho, aaya ho to 'Mark paid'.", dedupe_key=f"ebook-utr-{o.id}-{ref}")
    except Exception:
        pass
    return {"ok": True}


@router.get("/ebook/download/{token}")
def download(token: str, request: Request, db: Session = Depends(get_db)):
    if shop.rate_limited(_who(request) + ":ebdl", 20):
        return JSONResponse({"error": "Thoda ruko."}, status_code=429)
    got = ES.deliver(db, token)
    if got is None:
        raise HTTPException(404, "Download nahi mila: payment confirm nahi hui ya limit poori.")
    e, _o = got
    db.commit()
    safe = "".join(ch if ch.isalnum() or ch in " -_" else "" for ch in e.title).strip().replace(" ", "_")[:60] or "ebook"
    return Response(e.pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{safe}.pdf"', "Cache-Control": "private, no-store", "X-Robots-Tag": "noindex"})
