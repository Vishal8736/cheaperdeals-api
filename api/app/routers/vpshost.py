"""v24.21: "ye pura automation ko ham kise bhe vps par host kar paye" - Vishal's ask. A new, separate page: give
this project your own VPS's SSH login (host/port/username + password or private key, Linux or Windows), press one
button, and it sets up a FRESH copy of this backend there as a service that survives a reboot - alongside, not
instead of, the existing Render+Vercel flow (host.html/hostcli.py), which this file does not touch.

Same background-thread + DB-log pattern api/app/services/launch.py already uses for the Render/Vercel launcher
(see host.html's "running" auto-refresh), so the page can be left and checked on later."""
from __future__ import annotations

import json
import threading
import time

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import shopcfg as C
from ..services import settings_service as S
from ..services import vpscli
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])
_LOCK = threading.Lock()


def _log(db: Session, msg: str, level: str = "info") -> None:
    rows = _log_of(db)
    rows.append([level, msg[:300]])
    S.set_value(db, "vps_log", json.dumps(rows[-80:]))
    db.commit()


def _log_of(db: Session) -> list:
    try:
        return json.loads(S.get(db, "vps_log", "") or "[]")
    except ValueError:
        return []


def _state(db: Session) -> str:
    st = S.get(db, "vps_state", "") or "idle"
    if st == "running":
        try:
            if time.time() - float(S.get(db, "vps_ts", "0") or 0) > 20 * 60:  # a restart killed the thread midway
                return "error"
        except ValueError:
            return "error"
    return st


@router.get("/vpshost", response_class=HTMLResponse)
def vpshost_page(request: Request, db: Session = Depends(get_db)):
    v = {k: S.get(db, k, "") for k in ("vps_host", "vps_port", "vps_user", "vps_auth", "vps_os", "vps_app_port", "vps_admin_user")}
    return page(request, db, "vpshost.html", v=v, vstate=_state(db), vlog=_log_of(db), vurl=S.get(db, "vps_last_url", ""),
                has_secret=bool(C.read_secret(db, "vps_secret_enc")))


@router.post("/vpshost/test", dependencies=[Depends(verify_csrf)])
def vpshost_test(request: Request, host: str = Form(""), port: str = Form("22"), user: str = Form(""),
                  auth_method: str = Form("password"), secret: str = Form(""), passphrase: str = Form(""),
                  db: Session = Depends(get_db)):
    secret = secret or C.read_secret(db, "vps_secret_enc")  # blank box on a re-test means "use what's already saved"
    try:
        p = int(port or "22")
    except ValueError:
        p = 22
    r = vpscli.test_connection(host, p, user, auth_method, secret, passphrase)
    flash(request, "ok" if r["ok"] else "error", (f"Connection ho gaya. OS pehchana: {r['os']}." if r["ok"] else r["msg"]))
    return back("/vpshost")


@router.post("/vpshost/deploy", dependencies=[Depends(verify_csrf)])
def vpshost_deploy(request: Request, host: str = Form(""), port: str = Form("22"), user: str = Form(""),
                    auth_method: str = Form("password"), secret: str = Form(""), passphrase: str = Form(""),
                    os_choice: str = Form("auto"), app_port: str = Form("8000"),
                    admin_username: str = Form("admin"), admin_password: str = Form(""),
                    db: Session = Depends(get_db)):
    if _state(db) == "running":
        flash(request, "error", "Ek VPS setup pehle se chal raha hai. Khatam hone ka intezaar karo.")
        return back("/vpshost")
    try:
        p, ap = int(port or "22"), int(app_port or "8000")
    except ValueError:
        flash(request, "error", "Port number theek se bharo.")
        return back("/vpshost")
    secret = secret or C.read_secret(db, "vps_secret_enc")
    if not secret:
        flash(request, "error", "Password ya private key do (ya pehle 'Connection test karo' se ek baar save karo).")
        return back("/vpshost")
    for k, val in (("vps_host", host), ("vps_port", str(p)), ("vps_user", user), ("vps_auth", auth_method),
                   ("vps_os", os_choice), ("vps_app_port", str(ap)), ("vps_admin_user", admin_username)):
        S.set_value(db, k, val)
    C.save_secret(db, "vps_secret_enc", secret)
    S.set_value(db, "vps_state", "running")
    S.set_value(db, "vps_ts", str(time.time()))
    S.set_value(db, "vps_log", "[]")
    db.commit()
    args = (host, p, user, auth_method, secret, passphrase, os_choice, admin_username, admin_password, ap)
    background = request.app.state.cfg.app_env != "test"
    sf = request.app.state.database.SessionLocal
    if background:
        threading.Thread(target=_run, args=(sf, *args), daemon=True, name="vps-deploy").start()
    else:
        _run(sf, *args)
    flash(request, "ok", "VPS setup shuru ho gaya. Neeche haal dikhta hai (page khud refresh hogi).")
    return back("/vpshost")


def _run(session_factory, host, port, user, auth_method, secret, passphrase, os_choice, admin_username, admin_password, app_port) -> None:
    if not _LOCK.acquire(blocking=False):
        return
    db = session_factory()
    try:
        ok, url = vpscli.deploy(host, port, user, auth_method, secret, passphrase, os_choice, admin_username, admin_password, app_port,
                                 say=lambda m: _log(db, m))
        if ok:
            S.set_value(db, "vps_state", "ok")
            S.set_value(db, "vps_last_url", url)
        else:
            S.set_value(db, "vps_state", "error")
        db.commit()
    except Exception as e:  # never leave the page stuck on "running"
        db.rollback()
        S.set_value(db, "vps_state", "error")
        _log(db, f"Andar ki galti: {type(e).__name__}: {e}"[:250], "error")
    finally:
        db.close()
        _LOCK.release()
