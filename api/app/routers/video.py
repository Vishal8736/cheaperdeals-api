"""Short-video script agent page: drafts to copy for Reels/Shorts/TikTok. Text only - no video is made or posted here."""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from sqlalchemy.orm import Session

from ..models import VideoScript
from ..security import require_login, verify_csrf
from ..services import settings_service as S
from ..services import video_agent as V
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/video", response_class=HTMLResponse)
def video_page(request: Request, db: Session = Depends(get_db)):
    scripts = db.query(VideoScript).order_by(VideoScript.id.desc()).limit(60).all()
    return page(request, db, "video.html", scripts=scripts, cfg=V.config(db))


@router.post("/video/settings", dependencies=[Depends(verify_csrf)])
def settings(request: Request, daily: str = Form("3"), db: Session = Depends(get_db)):
    try:
        S.set_value(db, "video_daily", str(max(0, min(10, int(daily)))))
    except ValueError:
        pass
    db.commit()
    flash(request, "ok", "Video agent settings save ho gayi.")
    return back("/video")


@router.post("/video/run", dependencies=[Depends(verify_csrf)])
def run_now(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    database, rt = request.app.state.database, request.app.state.rt

    def go():
        from ..services.job_runner import run_job
        with database.SessionLocal() as s:
            run_job(s, rt, "video_run", trigger="manual")
            s.commit()
    background.add_task(go)
    flash(request, "ok", "Video script agent chal raha hai. Thodi der mein refresh karo.")
    return back("/video")


@router.post("/video/{vid}/delete", dependencies=[Depends(verify_csrf)])
def delete(vid: int, request: Request, db: Session = Depends(get_db)):
    v = db.get(VideoScript, vid)
    if v is None:
        raise HTTPException(404)
    db.delete(v)
    db.commit()
    flash(request, "ok", "Script delete ho gaya.")
    return back("/video")
