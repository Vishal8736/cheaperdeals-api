"""Admin page for the AI gateway (v24.48): free keys per provider, the private address + token, one click to connect this project's AI to it."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import aigw
from ..services import assistant as AI
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/aigateway", response_class=HTMLResponse)
def gw_page(request: Request, db: Session = Depends(get_db)):
    ps = aigw.providers(db)
    for p in ps:
        hit = aigw._models.get(p["id"])
        p["count"] = len(hit[1]) if hit else None
    c = AI.config(db)
    merged = sorted((f"{p['id']}/{m}" for p in ps for m in (aigw._models.get(p["id"], (0, []))[1])))
    return page(request, db, "aigateway.html", providers=ps, merged=merged[:600], merged_n=len(merged), paid=aigw.allow_paid(db), kinds=aigw.AUTO_NAMES, url=str(request.base_url).rstrip("/") + "/aiapi/v1",
                connected=c["base_url"] == aigw.LOCAL, can_add=len(aigw.custom_list(db)) < aigw.MAX_CUSTOM)


@router.post("/aigateway/key", dependencies=[Depends(verify_csrf)])
def gw_key(request: Request, db: Session = Depends(get_db), pid: str = Form(""), key: str = Form("")):
    try:
        aigw.save_key(db, pid, key)
        flash(request, "ok", "Key save ho gayi." if key.strip() else "Key hata di.")
    except aigw.GwError as e:
        flash(request, "error", str(e))
    return back("/aigateway")


@router.post("/aigateway/base", dependencies=[Depends(verify_csrf)])
def gw_base(request: Request, db: Session = Depends(get_db), pid: str = Form(""), base: str = Form("")):
    try:
        aigw.set_base(db, pid, base)
        flash(request, "ok", "Base URL save ho gaya." if base.strip() else "Base URL wapas built-in wala kar diya.")
    except aigw.GwError as e:
        flash(request, "error", str(e))
    return back("/aigateway")


@router.post("/aigateway/paid", dependencies=[Depends(verify_csrf)])
def gw_paid(request: Request, db: Session = Depends(get_db), on: str = Form("")):
    aigw.set_allow_paid(db, bool(on))
    flash(request, "ok", "Paid providers bhi auto mein chalenge (unka kharcha tumhare account par)." if on else "Auto sirf free-tier providers se chalega.")
    return back("/aigateway")


@router.post("/aigateway/test-all", dependencies=[Depends(verify_csrf)])
def gw_test_all(request: Request, db: Session = Depends(get_db)):
    ok, bad, total = 0, [], 0
    for p in aigw.providers(db):
        if not p["has_key"]:
            continue
        try:
            total += len(aigw.models_of(p, force=True))
            ok += 1
        except aigw.GwError as e:
            bad.append(str(e))
    if not ok and not bad:
        flash(request, "warn", "Kisi provider ki key nahi daali abhi.")
    else:
        flash(request, "ok" if ok else "error", f"{ok} providers se {total} models ek list mein aa gaye." + ((" Problem: " + " | ".join(bad))[:500] if bad else ""))
    return back("/aigateway")


@router.post("/aigateway/custom", dependencies=[Depends(verify_csrf)])
def gw_custom(request: Request, db: Session = Depends(get_db), name: str = Form(""), base: str = Form(""), key: str = Form("")):
    try:
        aigw.add_custom(db, name, base, key)
        flash(request, "ok", "Apna provider jod diya.")
    except aigw.GwError as e:
        flash(request, "error", str(e))
    return back("/aigateway")


@router.post("/aigateway/custom/remove", dependencies=[Depends(verify_csrf)])
def gw_custom_remove(request: Request, db: Session = Depends(get_db), pid: str = Form("")):
    aigw.remove_custom(db, pid)
    return back("/aigateway")


@router.post("/aigateway/test", dependencies=[Depends(verify_csrf)])
def gw_test(request: Request, db: Session = Depends(get_db), pid: str = Form("")):
    p = next((x for x in aigw.providers(db) if x["id"] == pid), None)
    if not p or not p["has_key"]:
        flash(request, "warn", "Pehle is provider ki key daalo.")
        return back("/aigateway")
    try:
        ms = aigw.models_of(p, force=True)
        flash(request, "ok", f"{p['name']}: {len(ms)} models mile. Auto yahan ye chunega: general {aigw._auto_model(p)}, code {aigw._auto_model(p, 'code')}, fast {aigw._auto_model(p, 'fast')}")
    except aigw.GwError as e:
        flash(request, "error", str(e))
    return back("/aigateway")


@router.post("/aigateway/token", dependencies=[Depends(verify_csrf)])
def gw_token(request: Request, db: Session = Depends(get_db), rotate: str = Form("")):
    t = aigw.token(db, rotate=bool(rotate))
    flash(request, "ok", "Gateway token (sirf bahar ke tool ke liye; is project ko iski zarurat nahi): " + t)
    return back("/aigateway")


@router.post("/aigateway/use", dependencies=[Depends(verify_csrf)])
def gw_use(request: Request, db: Session = Depends(get_db)):
    errs = AI.save_config(db, aigw.LOCAL, "", "auto", "openai", auto=True)
    flash(request, "error" if errs else "ok", " ".join(errs) or "Is project ki poori AI ab gateway se chalegi (model: auto, sab free providers mil kar).")
    db.commit()
    return back("/aigateway")
