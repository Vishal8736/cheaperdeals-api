"""Face lock routes (v24.47). /login/face* work after the password step (session `face_pending`); /face* need a full login."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..security import csrf_token, require_login, verify_csrf
from ..services import face as F
from ..services import webauthn_lite as W
from .deps import get_db
from .ui import back, flash, page

login_router = APIRouter()
router = APIRouter(dependencies=[Depends(require_login)])


def _rp(request: Request) -> tuple[str, str]:
    u = request.url
    return u.hostname or "", f"{u.scheme}://{u.netloc}"


def _err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg}, status_code=status)


# ---- settings page: add / remove a device ------------------------------------------------------------------------------------------
@router.get("/face", response_class=HTMLResponse)
def face_page(request: Request, db: Session = Depends(get_db)):
    rp, _ = _rp(request)
    return page(request, db, "face.html", creds=F.for_rp(db, rp), rp=rp, other=[c for c in F.load(db) if c.get("rp") != rp])


@router.post("/face/register/options", dependencies=[Depends(verify_csrf)])
def reg_options(request: Request):
    rp, _ = _rp(request)
    ch = W.new_challenge()
    request.session["face_reg"] = {"ch": ch, "ts": time.time()}
    user = request.session.get("user", "admin")
    return {"ok": True, "publicKey": {
        "challenge": ch, "rp": {"id": rp, "name": "AIO Autonomous Business Framework"},
        "user": {"id": W.b64e(b"aio-owner"), "name": user, "displayName": user},
        "pubKeyCredParams": [{"type": "public-key", "alg": -7}, {"type": "public-key", "alg": -257}],
        "authenticatorSelection": {"authenticatorAttachment": "platform", "userVerification": "required", "residentKey": "discouraged"},
        "attestation": "none", "timeout": 120000,
        "excludeCredentials": [{"type": "public-key", "id": c["id"]} for c in F.for_rp(request.app.state.database.SessionLocal(), rp)]}}


@router.post("/face/register/verify", dependencies=[Depends(verify_csrf)])
async def reg_verify(request: Request, db: Session = Depends(get_db)):
    st = request.session.pop("face_reg", None)
    if not st or time.time() - st["ts"] > 300:
        return _err("Time khatam ho gaya, dobara try karo.")
    try:
        body = await request.json()
        rp, origin = _rp(request)
        cred = W.parse_registration(body["attestationObject"], body["clientDataJSON"], st["ch"], origin, rp)
    except (W.WebAuthnError, KeyError, ValueError, TypeError) as e:
        return _err(f"Face lock nahi laga: {e}")
    F.add(db, rp, cred, str(body.get("name", "")) or "Is device ka face lock")
    return {"ok": True}


@router.post("/face/remove", dependencies=[Depends(verify_csrf)])
def remove(request: Request, db: Session = Depends(get_db), cid: str = Form("")):
    F.remove(db, cid)
    flash(request, "ok", "Face lock hata diya.")
    return back("/face")


# ---- login step 2 -----------------------------------------------------------------------------------------------------------------
def _pending(request: Request) -> bool:
    p = request.session.get("face_pending")
    return bool(p and time.time() - p.get("ts", 0) < F.PENDING_S)


@login_router.get("/login/face", response_class=HTMLResponse)
def login_face_page(request: Request):
    if not _pending(request):
        return RedirectResponse("/login", status_code=303)
    return request.app.state.templates.TemplateResponse(request, "login_face.html", {"user": None})


@login_router.post("/login/face/options")
def login_options(request: Request, db: Session = Depends(get_db)):
    if not _pending(request):
        return _err("Pehle password daalo.", 401)
    rp, _ = _rp(request)
    ch = W.new_challenge()
    request.session["face_pending"] = {**request.session["face_pending"], "ch": ch}
    return {"ok": True, "publicKey": {"challenge": ch, "rpId": rp, "userVerification": "required", "timeout": 120000,
                                      "allowCredentials": [{"type": "public-key", "id": c["id"]} for c in F.for_rp(db, rp)]}}


@login_router.post("/login/face/verify")
async def login_verify(request: Request, db: Session = Depends(get_db)):
    app, ip = request.app, (request.client.host if request.client else "unknown")
    p = request.session.get("face_pending")
    if not _pending(request) or not p.get("ch"):
        return _err("Pehle password daalo.", 401)
    if app.state.limiter.blocked(ip):
        return _err("Bahut galat koshish. 10 minute baad try karo.", 429)
    rp, origin = _rp(request)
    ch = p["ch"]
    request.session["face_pending"] = {**p, "ch": ""}  # one challenge, one try
    try:
        body = await request.json()
        cred = next((c for c in F.for_rp(db, rp) if c["id"] == body["id"]), None)
        if cred is None:
            raise W.WebAuthnError("ye device registered nahi hai")
        count = W.verify_assertion(cred, body["authenticatorData"], body["clientDataJSON"], body["signature"], ch, origin, rp)
    except (W.WebAuthnError, KeyError, ValueError, TypeError) as e:
        app.state.limiter.fail(ip)
        return _err(f"Face check pass nahi hua: {e}", 401)
    F.update_count(db, cred["id"], count)
    app.state.limiter.reset(ip)
    who = p["user"]
    request.session.clear()
    request.session["user"] = who
    csrf_token(request)
    return {"ok": True, "next": "/"}
