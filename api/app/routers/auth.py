from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..security import check_password, csrf_token, totp_ok, verify_csrf
from ..services import secretbox_settings as SB
from ..services import face as FACE
from ..services import settings_service as S
import json
import time

router = APIRouter()


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if request.session.get("user"):
        return RedirectResponse("/", status_code=303)
    return request.app.state.templates.TemplateResponse(request, "login.html", {"error": "", "user": None})


@router.post("/login", response_class=HTMLResponse)
async def login(request: Request, username: str = Form(""), password: str = Form(""), code: str = Form("")):
    app, ip = request.app, _ip(request)
    tpl = app.state.templates

    def deny(msg: str, status: int = 401):
        return tpl.TemplateResponse(request, "login.html", {"error": msg, "user": None}, status_code=status)
    if app.state.limiter.blocked(ip):
        return deny("Too many failed attempts. Wait 10 minutes and try again.", 429)
    cfg = app.state.cfg
    # v24.9.1: exactly ONE internal account exists (full control, no other "kind" of user) - this is the only
    # login path there is now. A non-matching username still runs check_password() against a real hash below
    # (never short-circuits), so there's no timing signal revealing whether a username is right or wrong.
    want_user, want_hash = cfg.admin_username, app.state.admin_hash
    _db = app.state.database.SessionLocal()
    try:  # v24.47: a login pushed to this (Render) server by the owner's PC (/internal/admin-login) replaces the one from the environment
        ov = json.loads(S.get(_db, "admin_login_ov", "") or "{}")
    except ValueError:
        ov = {}
    finally:
        _db.close()
    if ov.get("user") and ov.get("hash"):
        want_user, want_hash = ov["user"], ov["hash"]
    ok_user = hmac.compare_digest(username.encode(), want_user.encode())
    ok_pw = check_password(password, want_hash)
    who = ""
    if ok_user and ok_pw:
        db = app.state.database.SessionLocal()
        try:
            secret = SB.totp_secret(db, cfg)
        finally:
            db.close()
        if secret and not totp_ok(secret, code):
            app.state.limiter.fail(ip)
            return deny("Enter the 6-digit code from your authenticator app." if not code.strip() else "That 2FA code is wrong or expired.")
        who = want_user
        _db = app.state.database.SessionLocal()
        try:
            has_face = bool(FACE.for_rp(_db, request.url.hostname or ""))
        finally:
            _db.close()
        if has_face:  # v24.47: password was right: now the device's face/fingerprint check (Windows Hello / Face ID) must follow
            request.session.clear()
            request.session["face_pending"] = {"user": who, "ts": time.time(), "ch": ""}
            return RedirectResponse("/login/face", status_code=303)
    if who:
        app.state.limiter.reset(ip)
        request.session.clear()
        request.session["user"] = who
        csrf_token(request)
        return RedirectResponse("/", status_code=303)
    app.state.limiter.fail(ip)
    return deny("Wrong username or password.")


@router.post("/logout", dependencies=[Depends(verify_csrf)])
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
