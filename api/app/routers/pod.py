"""POD page: make designs, choose product types, push them to Printful/Printify, see what happened."""
from __future__ import annotations

import logging

from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from ..models import Design, PodItem
from ..security import require_login, verify_csrf
from ..services import art as _art, pod_agent, pod_art, pod_designer as D, pod_publish as PP
from ..services import settings_service as S
from ..services import shopcfg as C
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])
log = logging.getLogger("cheapedeal.pod")


def _listings(db: Session) -> dict:
    from ..models import Product
    from ..services import pod_relist
    can, ko, km = pod_relist.removable(db)
    q = db.query(Product).filter(Product.kind == "pod")
    return {"listed": q.filter(Product.listing_status == "listed").count(), "draft": q.filter(Product.listing_status != "listed").count(), "removable": len(can),
            "kept_orders": ko, "kept_manual": km, "limit": 40, "rows": q.order_by(Product.id.desc()).limit(40).all()}


@router.get("/pod", response_class=HTMLResponse)
def pod_page(request: Request, db: Session = Depends(get_db)):
    return _pod_view(request, db, "overview")


@router.get("/pod/designs", response_class=HTMLResponse)
def pod_designs_page(request: Request, db: Session = Depends(get_db)):
    return _pod_view(request, db, "designs")


@router.get("/pod/settings", response_class=HTMLResponse)
def pod_settings_page(request: Request, db: Session = Depends(get_db)):
    return _pod_view(request, db, "settings")


@router.get("/pod/listings", response_class=HTMLResponse)
def pod_listings_page(request: Request, db: Session = Depends(get_db)):
    return _pod_view(request, db, "listings")


@router.get("/pod/care", response_class=HTMLResponse)
def pod_care_page(request: Request, db: Session = Depends(get_db)):
    return _pod_view(request, db, "care")


@router.post("/pod/relist", dependencies=[Depends(verify_csrf)])
def pod_relist_now(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    from ..services import pod_relist
    if not pod_agent.connections(db):
        flash(request, "warn", "Pehle Printful/Printify jodo.")
        return back("/pod/listings")
    try:
        name = pod_relist.backup(request.app.state.rt.cfg, db)
    except Exception as e:
        flash(request, "bad", f"Backup nahi bana ({str(e)[:80]}), isliye kuch hataya nahi.")
        return back("/pod/listings")
    _bg(request, background, lambda s, rt, cfg: pod_relist.run(s, rt, cfg))
    flash(request, "ok", f"Backup ban gaya ({name or 'is database par file backup nahi, Render DB ka apna backup rakho'}). Dobara listing chal rahi hai, kuch minute baad refresh karo.")
    return back("/pod/listings")


def _pod_view(request: Request, db: Session, view: str):
    designs = db.query(Design).order_by(Design.id.desc()).limit(24).all()
    items: dict[int, list[PodItem]] = {}
    for it in db.query(PodItem).filter(PodItem.design_id.in_([d.id for d in designs] or [0])).order_by(PodItem.id).all():
        items.setdefault(it.design_id, []).append(it)
    trend_cfg = {"on": S.get_bool(db, "pod_trend_on"), "region": S.get(db, "youtube_trend_region", "IN"), "key": bool(C.read_secret(db, "youtube_api_key"))}
    import json as _j
    try:
        care = _j.loads(S.get(db, "pod_care_report", "") or "{}")
    except Exception:
        care = {}
    return page(request, db, "pod.html", view=view, podtab=view, care=care, ls=(_listings(db) if view == "listings" else {}), cfg=D.config(db), types=PP.PRODUCT_TYPES, designs=designs, items=items, conns=pod_agent.connections(db), n=PP.counts(db),
                niches=sorted(D.NICHES), niches_raw=S.get(db, "pod_niches", ""), art=_art.config(db), trend=trend_cfg,
                prices={k: S.get(db, f"pod_price_{k}", v["price"]) for k, v in PP.PRODUCT_TYPES.items()}, space=pod_art.space(), ship={k: str(PP.ship_estimate(db, k)) for k in PP.PRODUCT_TYPES}, ship_mode=PP.ship_mode(db), motifs=S.get(db, "pod_motifs", "") not in ("0", "false"), colors=PP.n_colors(db))


@router.get("/pod/design/{did}.png")
def pod_preview(did: int, db: Session = Depends(get_db)):
    d = db.get(Design, did)
    if d is None:
        raise HTTPException(404)
    return Response(D.png_of(d), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/pod/settings", dependencies=[Depends(verify_csrf)])
async def pod_settings(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    S.set_value(db, "pod_niches", ",".join(x.strip().lower() for x in str(f.get("niches", "")).split(",") if x.strip())[:300])
    S.set_value(db, "pod_types", ",".join(t for t in f.getlist("types") if t in PP.PRODUCT_TYPES))
    for k, lo, hi, default in (("pod_daily", 1, 30, 4), ("pod_batch", 1, 5, 2)):
        try:
            S.set_value(db, k, str(max(lo, min(hi, int(str(f.get(k, default)) or default)))))
        except ValueError:
            pass
    S.set_value(db, "pod_ship_mode", "free" if f.get("pod_ship_mode") == "free" else "charge")
    for k in PP.PRODUCT_TYPES:
        try:
            v = Decimal(str(f.get(f"ship_{k}", "") or "").strip())
            if v >= 0:
                S.set_value(db, f"pod_ship_{k}", str(v.quantize(Decimal("0.01"))))
        except Exception:
            pass
    S.set_value(db, "pod_ai_art", "1" if f.get("pod_ai_art") else "0")
    S.set_value(db, "pod_motifs", "1" if f.get("pod_motifs") else "0")
    try:
        S.set_value(db, "pod_colors", str(max(1, min(6, int(str(f.get("pod_colors", 4)) or 4)))))
    except ValueError:
        pass
    for k, lo, hi in (("art_daily", 1, 30),):
        try:
            S.set_value(db, k, str(max(lo, min(hi, int(str(f.get(k, 3)) or 3)))))
        except ValueError:
            pass
    for k in ("art_base_url", "art_model", "art_size"):
        v = str(f.get(k, "")).strip()[:120]
        if v:
            S.set_value(db, k, v)
    from ..services import traffic as _tr
    _tr.save_secret(db, "art_api_key", str(f.get("art_api_key", "")))
    S.set_value(db, "pod_trend_on", "true" if f.get("pod_trend_on") == "1" else "false")
    region = str(f.get("youtube_trend_region", "")).strip().upper()[:2]
    if region:
        S.set_value(db, "youtube_trend_region", region)
    C.save_secret(db, "youtube_api_key", str(f.get("youtube_api_key", "")))
    try:
        S.set_value(db, "pod_markup", str(max(1.2, min(6.0, float(str(f.get("pod_markup", "2.2")))))))
    except ValueError:
        pass
    for k in PP.PRODUCT_TYPES:
        try:
            v = float(str(f.get(f"price_{k}", "")))
            if 1 <= v <= 500:
                S.set_value(db, f"pod_price_{k}", f"{v:.2f}")
        except ValueError:
            pass
    db.commit()
    flash(request, "ok", "POD settings save ho gayi.")
    return back("/pod/settings")


def _bg(request: Request, background: BackgroundTasks, fn) -> None:
    database, rt = request.app.state.database, request.app.state.rt

    def go():
        with database.SessionLocal() as s:
            try:
                fn(s, rt, rt.cfg)
                s.commit()
            except Exception:
                s.rollback()
                log.exception("pod background task failed")
    background.add_task(go)


@router.post("/pod/make", dependencies=[Depends(verify_csrf)])
def pod_make(request: Request, background: BackgroundTasks, niche: str = Form("positive"), text: str = Form(""), push: str = Form(""), art: str = Form(""), db: Session = Depends(get_db)):
    niche = (niche or "positive").strip().lower()[:80]
    try:
        if text.strip():
            d = D.make_design(db, niche, text, "manual", art=(True if art == "1" else (False if art == "0" else None)))
        else:
            pick = D.slogans(db, niche, 1)
            if not pick:
                flash(request, "warn", f"'{niche}' ke naye slogans nahi mile: apna text likho ya AI model jodo.")
                return back("/pod")
            d = D.make_design(db, niche, pick[0][0], pick[0][1], art=(True if art == "1" else (False if art == "0" else None)))
    except ValueError as e:
        flash(request, "bad", str(e))
        return back("/pod")
    db.commit()
    if push == "1":
        did = d.id
        _bg(request, background, lambda s, rt, cfg: _publish_all(s, rt, cfg, did))
        flash(request, "ok", f"Design '{d.text}' ban gaya aur supplier ko bheja ja raha hai (kuch minute). Neeche haal dikhega.")
    else:
        flash(request, "ok", f"Design '{d.text}' ban gaya.")
    return back("/pod")


def _publish_all(s: Session, rt, cfg, did: int) -> None:
    d = s.get(Design, did)
    if d is None:
        return
    types = [t for t in D.config(s)["types"] if t in PP.PRODUCT_TYPES]
    for conn in pod_agent.connections(s):
        for t in types:
            PP.publish_item(s, rt, cfg, d, conn, t)
            s.commit()


@router.post("/pod/publish/{did}", dependencies=[Depends(verify_csrf)])
def pod_publish(did: int, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    if db.get(Design, did) is None:
        raise HTTPException(404)
    if not pod_agent.connections(db):
        flash(request, "warn", "Pehle Programs page se Printful ya Printify jodo.")
        return back("/pod")
    _bg(request, background, lambda s, rt, cfg: _publish_all(s, rt, cfg, did))
    flash(request, "ok", "Supplier ko bheja ja raha hai. Kuch minute baad page refresh karo.")
    return back("/pod")


@router.post("/pod/retry", dependencies=[Depends(verify_csrf)])
def pod_retry(request: Request, background: BackgroundTasks):
    _bg(request, background, lambda s, rt, cfg: pod_agent.retry_errors(s, rt, cfg, 12, manual=True))
    flash(request, "ok", "Galti wale items dobara try ho rahe hain.")
    return back("/pod")
