"""Browser agent page: queue product pages, watch what it reads, and the Live view where YOU solve a CAPTCHA when the agent stops at one."""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from ..models import BrowserTask
from ..security import require_login, verify_csrf
from ..services import browser_agent as BA
from ..services import obscura
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])
log = logging.getLogger("cheapedeal.browser")


@router.get("/browser", response_class=HTMLResponse)
def browser_page(request: Request, db: Session = Depends(get_db)):
    tasks = db.query(BrowserTask).order_by(BrowserTask.id.desc()).limit(60).all()
    waiting = [t for t in tasks if t.status == "needs_human"]
    return page(request, db, "browser.html", tasks=tasks, waiting=waiting, cfg=BA.config(db), live=BA.SESSION["cdp"] is not None)


@router.post("/browser/settings", dependencies=[Depends(verify_csrf)])
async def settings(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    S.set_value(db, "browser_on", "true" if f.get("on") == "1" else "false")
    S.set_value(db, "obscura_path", str(f.get("binary", "")).strip().strip('"')[:400])
    S.set_value(db, "browser_cdp_url", str(f.get("cdp_url", "")).strip()[:200])
    S.set_value(db, "obscura_args", (str(f.get("args", "")).strip() or "serve --port {port}")[:200])
    for key, lo, hi in (("browser_port", 1024, 65535), ("browser_batch", 1, 10), ("browser_watch_hours", 1, 168)):
        try:
            S.set_value(db, key, str(max(lo, min(hi, int(str(f.get(key, "")) or 0) or lo))))
        except ValueError:
            pass
    mk = str(f.get("markup", "")).strip()
    if mk:
        try:
            S.set_value(db, "browser_markup", str(max(5, min(900, float(mk)))))
        except ValueError:
            pass
    BA.drop_session()
    db.commit()
    flash(request, "ok", "Browser settings save ho gayi.")
    return back("/browser")


@router.post("/browser/add", dependencies=[Depends(verify_csrf)])
def add(request: Request, urls: str = Form(""), db: Session = Depends(get_db)):
    a, s = BA.add_urls(db, urls)
    db.commit()
    flash(request, "ok" if a else "warn", f"{a} page line mein lage" + (f", {s} chhode (galat link ya pehle se hai)" if s else "") + ("." if a else ". Har line mein ek https:// link likho."))
    return back("/browser")


@router.post("/browser/recipe", dependencies=[Depends(verify_csrf)])
def recipe(request: Request, steps: str = Form(...), db: Session = Depends(get_db)):
    try:
        data = json.loads(steps)
        if not isinstance(data, list) or not data or not all(isinstance(x, dict) for x in data):
            raise ValueError
    except ValueError:
        flash(request, "bad", "Recipe JSON list honi chahiye, jaise [{\"do\":\"goto\",\"url\":\"https://...\"},{\"do\":\"extract\",\"selector\":\"h1\",\"as\":\"naam\"}]")
        return back("/browser")
    first = next((s.get("url", "") for s in data if s.get("do") == "goto"), "")
    db.add(BrowserTask(kind="recipe", url=str(first)[:1000], recipe_json=json.dumps(data)))
    db.commit()
    flash(request, "ok", "Recipe line mein lag gayi.")
    return back("/browser")


@router.post("/browser/task/{tid}/resume", dependencies=[Depends(verify_csrf)])
def resume(tid: int, request: Request, db: Session = Depends(get_db)):
    ok = BA.resume(db, tid)
    db.commit()
    sched = getattr(request.app.state, "scheduler", None)
    if ok and sched is not None:
        sched._due["browser_run"] = 0  # run the agent right away
    flash(request, "ok" if ok else "warn", "Agent wahin se aage padhega." if ok else "Ye task ab insaan ka intezar nahi kar raha.")
    return back("/browser")


@router.post("/browser/task/{tid}/retry", dependencies=[Depends(verify_csrf)])
def retry(tid: int, request: Request, db: Session = Depends(get_db)):
    t = db.get(BrowserTask, tid)
    if t is not None and t.status in ("error", "done"):
        t.status, t.note, t.attempts = "queued", "", 0
        db.commit()
        flash(request, "ok", "Dobara line mein laga diya.")
    return back("/browser")


@router.post("/browser/task/{tid}/cancel", dependencies=[Depends(verify_csrf)])
def cancel(tid: int, request: Request, db: Session = Depends(get_db)):
    t = db.get(BrowserTask, tid)
    if t is not None and t.status in ("queued", "needs_human"):
        if t.status == "needs_human":
            BA.drop_session()
        t.status, t.note = "error", "Tumne cancel kiya"
        db.commit()
    return back("/browser")


# ---- Live view: a refreshing screenshot with click / type forwarding (this is how YOU solve a CAPTCHA) ----------------------------------
@router.get("/browser/live.png")
def live_png(db: Session = Depends(get_db)):
    cdp = BA.SESSION["cdp"]
    if cdp is None:
        raise HTTPException(404, "Browser abhi khula nahi hai")
    try:
        png = cdp.screenshot()
    except Exception as e:
        raise HTTPException(502, str(e)[:120])
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/browser/live/click", dependencies=[Depends(verify_csrf)])
async def live_click(request: Request):
    cdp = BA.SESSION["cdp"]
    b = await request.json()
    if cdp is None:
        return JSONResponse({"error": "Browser khula nahi"}, status_code=409)
    try:
        fx, fy = float(b.get("fx")), float(b.get("fy"))
        if not (0 <= fx <= 1 and 0 <= fy <= 1):
            raise ValueError
        cdp.click_at(fx * obscura.VIEW_W, fy * obscura.VIEW_H)
    except (TypeError, ValueError):
        return JSONResponse({"error": "Click ki jagah galat"}, status_code=422)
    except Exception as e:
        return JSONResponse({"error": str(e)[:120]}, status_code=502)
    return {"ok": True}


@router.post("/browser/live/type", dependencies=[Depends(verify_csrf)])
async def live_type(request: Request):
    cdp = BA.SESSION["cdp"]
    b = await request.json()
    if cdp is None:
        return JSONResponse({"error": "Browser khula nahi"}, status_code=409)
    try:
        if b.get("text"):
            cdp.type_text(str(b["text"])[:300])
        if b.get("key"):
            cdp.press(str(b["key"]))
    except Exception as e:
        return JSONResponse({"error": str(e)[:120]}, status_code=502)
    return {"ok": True}
