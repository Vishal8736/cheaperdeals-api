"""Ebook page: make ebooks (AI, planner, your own text or PDF), approve and price them, see orders, mark UPI/manual payments as paid."""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from ..models import Ebook, EbookOrder
from ..security import require_login, verify_csrf
from ..services import ebook_shop as ES
from ..services import ext_sales as ES_X
from ..services import ebook_writer as W
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])
log = logging.getLogger("cheapedeal.ebook")


@router.get("/ebook", response_class=HTMLResponse)
def ebook_page(request: Request, db: Session = Depends(get_db)):
    from ..services import assistant, mode as MODE
    books = db.query(Ebook).order_by(Ebook.id.desc()).limit(60).all()
    titles = {b.id: b.title for b in books}
    orders = db.query(EbookOrder).order_by(EbookOrder.id.desc()).limit(40).all()
    return page(request, db, "ebook.html", books=books, orders=orders, titles=titles, cfg=W.config(db), planners=W.PLANNERS, topics=sorted(W.TOPICS), number=ES.number,
                ai_ready=assistant.configured(db), on=MODE.is_on(db, "ebook"), revenue=ES.revenue(db, 30), site=ES.site_base(db),
                pending=sum(1 for o in orders if o.status == "pending"), gum=ES_X.has_token(db), gum_last=S.get(db, "gumroad_last_sync", ""))


@router.get("/ebook/cover/{eid}.png")
def cover(eid: int, db: Session = Depends(get_db)):
    e = db.get(Ebook, eid)
    if e is None:
        raise HTTPException(404)
    return Response(e.cover, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/ebook/pdf/{eid}.pdf")
def pdf(eid: int, db: Session = Depends(get_db)):
    e = db.get(Ebook, eid)
    if e is None or not e.pdf:
        raise HTTPException(404)
    return Response(e.pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="ebook-{eid}.pdf"'})


@router.post("/ebook/settings", dependencies=[Depends(verify_csrf)])
async def settings(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    S.set_value(db, "ebook_niches", ",".join(x.strip().lower() for x in str(f.get("niches", "")).split(",") if x.strip())[:300])
    try:
        S.set_value(db, "ebook_daily", str(max(1, min(10, int(str(f.get("daily", "1")) or 1)))))
    except ValueError:
        pass
    for key, field in (("ebook_price", "price"), ("ebook_price_planner", "price_planner")):
        try:
            v = Decimal(str(f.get(field, "")).strip())
            if Decimal("0.99") <= v <= Decimal("199"):
                S.set_value(db, key, f"{v:.2f}")
        except InvalidOperation:
            pass
    S.set_value(db, "ebook_autolist", "true" if f.get("autolist") == "1" else "false")
    db.commit()
    flash(request, "ok", "Ebook settings save ho gayi.")
    return back("/ebook")


def _bg(request: Request, background: BackgroundTasks, fn) -> None:
    database, rt = request.app.state.database, request.app.state.rt

    def go():
        with database.SessionLocal() as s:
            try:
                fn(s, rt)
                s.commit()
            except Exception as e:
                s.rollback()
                log.warning("ebook background task failed: %s", e)
                from ..services.agents import event
                event(s, "ebook", f"Ebook nahi bana: {str(e)[:200]}", "warn")
    background.add_task(go)


@router.post("/ebook/make", dependencies=[Depends(verify_csrf)])
def make(request: Request, background: BackgroundTasks, kind: str = Form("planner"), niche: str = Form("productivity"), topic: str = Form(""), planner: str = Form("habit"),
         db: Session = Depends(get_db)):
    niche = (niche or "productivity").strip().lower()[:80]
    if kind == "ai":
        from ..services import assistant
        if not assistant.configured(db):
            flash(request, "warn", "AI model nahi jura. AI page par Base URL + key daalo, ya planner banao / apna text daalo.")
            return back("/ebook")
        t = (topic or "").strip()[:140] or (W.TOPICS.get(niche) or [f"A Practical Beginner's Guide to {niche.title()}"])[0]
        _bg(request, background, lambda s, rt: W.make_ai(s, t, niche))
        flash(request, "ok", f"AI '{t}' likh raha hai (2-5 minute). Ebook page refresh karte raho: draft ban kar aayega.")
        return back("/ebook")
    try:
        e = W.make_planner(db, planner, niche)
    except ValueError as ex:
        flash(request, "bad", str(ex))
        return back("/ebook")
    db.commit()
    flash(request, "ok", f"'{e.title}' ({e.pages} pages) ban gaya: draft hai.")
    return back("/ebook")


@router.post("/ebook/text", dependencies=[Depends(verify_csrf)])
def from_text(request: Request, title: str = Form(...), niche: str = Form("general"), subtitle: str = Form(""), description: str = Form(""), text: str = Form(...), price: str = Form(""),
              db: Session = Depends(get_db)):
    try:
        p = Decimal(price).quantize(Decimal("0.01")) if price.strip() else None
        e = W.from_text(db, title, niche.strip().lower()[:80], text, subtitle.strip()[:300], description.strip()[:1500], p)
    except (ValueError, InvalidOperation) as ex:
        flash(request, "bad", str(ex) if isinstance(ex, ValueError) else "Price sahi nahi hai.")
        return back("/ebook")
    db.commit()
    flash(request, "ok", f"'{e.title}' ({e.pages} pages) ban gaya: draft hai. Dekh kar List karo.")
    return back("/ebook")


@router.post("/ebook/upload", dependencies=[Depends(verify_csrf)])
async def upload(request: Request, title: str = Form(...), niche: str = Form("general"), subtitle: str = Form(""), description: str = Form(""), price: str = Form(""),
                 file: UploadFile = File(...), db: Session = Depends(get_db)):
    data = await file.read(W.MAX_PDF + 1)
    try:
        import re
        pages = max(1, len(re.findall(rb"/Type\s*/Page(?![a-z])", data)))
        p = Decimal(price).quantize(Decimal("0.01")) if price.strip() else None
        e = W.save(db, title=title, subtitle=subtitle.strip()[:300], niche=niche.strip().lower()[:80], description=description.strip()[:1500] or title, pdf=data, pages=pages, source="upload", price=p)
    except (ValueError, InvalidOperation) as ex:
        flash(request, "bad", str(ex) if isinstance(ex, ValueError) else "Price sahi nahi hai.")
        return back("/ebook")
    db.commit()
    flash(request, "ok", f"Tumhari PDF '{e.title}' jud gayi: draft hai. List karne se pehle ek baar dekh lo.")
    return back("/ebook")


@router.post("/ebook/{eid}/status", dependencies=[Depends(verify_csrf)])
def set_status(eid: int, request: Request, status: str = Form(...), db: Session = Depends(get_db)):
    e = db.get(Ebook, eid)
    if e is None or status not in ("listed", "hidden", "draft"):
        raise HTTPException(404)
    e.status = status
    db.commit()
    from ..services import shop
    shop.drop_cache()
    flash(request, "ok", {"listed": "Website par laga diya.", "hidden": "Website se hata diya.", "draft": "Draft mein rakha."}[status])
    return back("/ebook")


@router.post("/ebook/{eid}/price", dependencies=[Depends(verify_csrf)])
def set_price(eid: int, request: Request, price: str = Form(...), db: Session = Depends(get_db)):
    e = db.get(Ebook, eid)
    try:
        v = Decimal(price).quantize(Decimal("0.01"))
    except InvalidOperation:
        v = Decimal("0")
    if e is None or not (Decimal("0.99") <= v <= Decimal("199")):
        flash(request, "bad", "Price 0.99 se 199 USD ke beech chahiye.")
        return back("/ebook")
    e.price_usd = v
    db.commit()
    flash(request, "ok", "Price badal gaya.")
    return back("/ebook")


@router.post("/ebook/{eid}/link", dependencies=[Depends(verify_csrf)])
def set_link(eid: int, request: Request, url: str = Form(""), db: Session = Depends(get_db)):
    from ..services import ext_sales, shop
    e = db.get(Ebook, eid)
    if e is None:
        raise HTTPException(404)
    try:
        e.external_url = ext_sales.clean_link(url)
    except ValueError as ex:
        flash(request, "bad", str(ex))
        return back("/ebook")
    db.commit()
    shop.drop_cache()
    flash(request, "ok", "Bahar ka buy link laga diya: ab Buy button wahin le jaayega." if e.external_url else "Bahar ka link hata diya: apna checkout chalega.")
    return back("/ebook")


@router.post("/ebook/gumroad", dependencies=[Depends(verify_csrf)])
def gumroad(request: Request, token: str = Form(""), sync: str = Form(""), db: Session = Depends(get_db)):
    from ..services import ext_sales
    if token.strip():
        ext_sales.save_token(db, token)
        db.commit()
    if sync == "1" or token.strip():
        r = ext_sales.sync_gumroad(db)
        db.commit()
        if r["error"]:
            flash(request, "bad", r["error"])
        else:
            flash(request, "ok", f"Gumroad sync: {r['new']} nayi bikri, {r['updated']} badli.")
    return back("/ebook")


@router.post("/ebook/{eid}/delete", dependencies=[Depends(verify_csrf)])
def delete(eid: int, request: Request, db: Session = Depends(get_db)):
    e = db.get(Ebook, eid)
    if e is None:
        raise HTTPException(404)
    if db.query(EbookOrder).filter(EbookOrder.ebook_id == eid, EbookOrder.status == "paid").count():
        e.status = "hidden"  # customers who paid keep their download: never delete a sold book
        db.commit()
        flash(request, "warn", "Is ebook ke paid customers hain, isliye delete nahi kiya: sirf website se hata diya.")
        return back("/ebook")
    db.query(EbookOrder).filter(EbookOrder.ebook_id == eid).delete()
    db.delete(e)
    db.commit()
    flash(request, "ok", "Ebook delete ho gaya.")
    return back("/ebook")


@router.post("/ebook/order/{oid}/paid", dependencies=[Depends(verify_csrf)])
def order_paid(oid: int, request: Request, db: Session = Depends(get_db)):
    o = db.get(EbookOrder, oid)
    if o is None:
        raise HTTPException(404)
    changed = ES.mark_paid(db, o, by="manual")
    db.commit()
    flash(request, "ok" if changed else "warn", f"{ES.number(o)} paid mark ho gaya. Customer ko download link: {ES.download_url(db, o)}" if changed else "Ye order pehle se paid/band hai.")
    return back("/ebook")


@router.post("/ebook/order/{oid}/cancel", dependencies=[Depends(verify_csrf)])
def order_cancel(oid: int, request: Request, db: Session = Depends(get_db)):
    o = db.get(EbookOrder, oid)
    if o is not None and o.status == "pending":
        o.status = "cancelled"
        db.commit()
        flash(request, "ok", "Order cancel ho gaya.")
    return back("/ebook")


@router.post("/ebook/order/{oid}/refund", dependencies=[Depends(verify_csrf)])
def order_refund(oid: int, request: Request, db: Session = Depends(get_db)):
    o = db.get(EbookOrder, oid)
    if o is None:
        raise HTTPException(404)
    ok, msg = ES.refund(db, o)
    db.commit()
    flash(request, "ok" if ok else "bad", msg)
    return back("/ebook")
