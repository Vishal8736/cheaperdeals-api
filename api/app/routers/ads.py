"""Ads DRAFT page: ad copy + a suggested daily budget to copy into Google Ads / Meta Ads Manager yourself. Nothing here
holds an ad-account token or spends money; CSV export is for pasting into Ads Editor / a bulk-upload sheet."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from sqlalchemy.orm import Session

from ..models import AdDraft
from ..security import require_login, verify_csrf
from ..services import ads_planner as AD
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/ads", response_class=HTMLResponse)
def ads_page(request: Request, db: Session = Depends(get_db)):
    drafts = db.query(AdDraft).order_by(AdDraft.id.desc()).limit(60).all()
    return page(request, db, "ads.html", drafts=drafts, cfg=AD.config(db))


@router.get("/ads.csv")
def ads_csv(db: Session = Depends(get_db)):
    return Response(AD.to_csv(db), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="ad-drafts.csv"'})


@router.post("/ads/settings", dependencies=[Depends(verify_csrf)])
def settings(request: Request, daily: str = Form("2"), default_budget: str = Form("5.00"), db: Session = Depends(get_db)):
    try:
        S.set_value(db, "ads_daily", str(max(0, min(10, int(daily)))))
    except ValueError:
        pass
    try:
        v = Decimal(default_budget.strip()).quantize(Decimal("0.01"))
        if Decimal("0.50") <= v <= Decimal("500"):
            S.set_value(db, "ads_default_budget", str(v))
    except (InvalidOperation, ValueError):
        pass
    db.commit()
    flash(request, "ok", "Ads agent settings save ho gayi.")
    return back("/ads")


@router.post("/ads/run", dependencies=[Depends(verify_csrf)])
def run_now(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    database, rt = request.app.state.database, request.app.state.rt

    def go():
        from ..services.job_runner import run_job
        with database.SessionLocal() as s:
            run_job(s, rt, "ads_run", trigger="manual")
            s.commit()
    background.add_task(go)
    flash(request, "ok", "Ads draft agent chal raha hai. Thodi der mein refresh karo.")
    return back("/ads")


@router.post("/ads/{aid}/delete", dependencies=[Depends(verify_csrf)])
def delete(aid: int, request: Request, db: Session = Depends(get_db)):
    a = db.get(AdDraft, aid)
    if a is None:
        raise HTTPException(404)
    db.delete(a)
    db.commit()
    flash(request, "ok", "Draft delete ho gaya.")
    return back("/ads")
