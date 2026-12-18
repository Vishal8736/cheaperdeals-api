"""Store Manager AI page (v24.64) + POD reset button."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import assistant as AI, pod_relist, store_agent
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/storeagent", response_class=HTMLResponse)
def storeagent_page(request: Request, db: Session = Depends(get_db)):
    return page(request, db, "storeagent.html", ai_on=AI.configured(db), result=request.session.pop("sa_result", None))


@router.post("/storeagent/run", dependencies=[Depends(verify_csrf)])
def storeagent_run(request: Request, prompt: str = Form(""), db: Session = Depends(get_db)):
    if not prompt.strip():
        flash(request, "warn", "Kuch likho: kya karna hai.")
        return back("/storeagent")
    try:
        r = store_agent.run(db, request.app.state.rt.cfg, prompt.strip())
        request.session["sa_result"] = {"prompt": prompt[:300], "reply": r["reply"], "model": r.get("model", ""),
                                        "steps": [{"tool": s["tool"], "args": str(s["args"])[:120], "result": s["result"][:160]} for s in r["steps"]][:12]}
    except AI.AIError as e:
        flash(request, "bad", str(e)[:300])
    return back("/storeagent")


@router.post("/pod/reset", dependencies=[Depends(verify_csrf)])
def pod_reset(request: Request, confirm: str = Form(""), db: Session = Depends(get_db)):
    if confirm.strip().upper() != "RESET":
        flash(request, "warn", "Reset ke liye box me RESET likhna zaroori hai.")
        return back("/pod/listings")
    r = pod_relist.reset_pod(db, request.app.state.rt.cfg)
    flash(request, "ok", f"POD reset ho gaya: {r['removed']} products hate, {r['hidden']} chhupaye, {r['designs']} designs saaf. Backup: {r['backup'] or 'nahi'}. Agent ab shuru se banayega.")
    return back("/pod/listings")
