"""POD Manager page (v24.53): margin, profit, problems and advice for the whole print-on-demand business, in one place."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import pod_manager as M, pod_publish as PP
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/podmanager")
def podmanager_page(request: Request, days: int = 30, db: Session = Depends(get_db)):
    days = days if days in (7, 30, 90) else 30
    a = M.audit(db, days)
    try:
        last = json.loads(S.get(db, "pod_mgr_report", "") or "{}")
    except Exception:
        last = {}
    try:
        care = json.loads(S.get(db, "pod_care_report", "") or "{}")
    except Exception:
        care = {}
    from ..services import pod_limiter
    return page(request, db, "podmanager.html", a=a, last=last, care=care, cool=int(pod_limiter.any_cooling()), days=days, autofix=S.get(db, "pod_mgr_autofix", "1") not in ("0", "false"),
                floor=S.get(db, "min_margin_pct", ""), labels={k: v["label"] for k, v in PP.PRODUCT_TYPES.items()})


@router.post("/podmanager/settings", dependencies=[Depends(verify_csrf)])
def podmanager_settings(request: Request, autofix: str = Form(""), db: Session = Depends(get_db)):
    S.set_value(db, "pod_mgr_autofix", "1" if autofix == "1" else "0")
    db.commit()
    flash(request, "ok", "POD Manager ki setting save ho gayi.")
    return back("/podmanager")


@router.post("/podmanager/run", dependencies=[Depends(verify_csrf)])
def podmanager_run(request: Request, db: Session = Depends(get_db)):
    res = M.run(db, request.app.state.rt, request.app.state.rt.cfg)
    db.commit()
    if res.get("paused"):
        flash(request, "warn", "Engine paused hai.")
    else:
        flash(request, "ok", f"Check poora: {res['bad']} product mein margin dikkat, {res['fixed']} ki keemat sudhari.")
    return back("/podmanager")
