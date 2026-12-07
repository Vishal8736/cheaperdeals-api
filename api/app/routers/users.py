"""Account page: 2FA for the one internal account.

v24.9.1: this project has exactly ONE internal account - no "add a team member", no roles, no second kind of
user. That used to live here too (operator/viewer accounts); it's gone on the owner's explicit request. What's
left is just this account's own two-factor login, which has nothing to do with multi-user support."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, totp_new_secret, totp_ok, totp_uri, verify_csrf
from ..services import secretbox_settings as SB
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/users", response_class=HTMLResponse)
def users_page(request: Request, db: Session = Depends(get_db)):
    cfg = request.app.state.cfg
    pending = SB.pending_secret(db, cfg)
    return page(request, db, "users.html", totp_on=S.get_bool(db, "totp_enabled"),
                pending=pending, uri=totp_uri(pending, cfg.admin_username) if pending else "", admin=cfg.admin_username)


@router.post("/users/2fa/start", dependencies=[Depends(verify_csrf)])
def tfa_start(request: Request, db: Session = Depends(get_db)):
    SB.set_pending(db, request.app.state.cfg, totp_new_secret())
    db.commit()
    return back("/users")


@router.post("/users/2fa/confirm", dependencies=[Depends(verify_csrf)])
def tfa_confirm(request: Request, db: Session = Depends(get_db), code: str = Form("")):
    cfg = request.app.state.cfg
    sec = SB.pending_secret(db, cfg)
    if sec and totp_ok(sec, code):
        SB.activate(db, cfg, sec)
        db.commit()
        flash(request, "ok", "2FA is ON. From now on login needs the 6-digit code.")
    else:
        flash(request, "error", "Wrong code. Check the phone clock and try again.")
    return back("/users")


@router.post("/users/2fa/off", dependencies=[Depends(verify_csrf)])
def tfa_off(request: Request, db: Session = Depends(get_db), code: str = Form("")):
    cfg = request.app.state.cfg
    if totp_ok(SB.totp_secret(db, cfg), code):
        SB.disable(db)
        db.commit()
        flash(request, "ok", "2FA is OFF.")
    else:
        flash(request, "error", "Enter a valid current code to turn 2FA off.")
    return back("/users")
