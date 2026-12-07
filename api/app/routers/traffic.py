"""Traffic page: blog posts (review / publish), social channels, newsletter settings, what was sent."""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..models import Post, SocialPost, Subscriber
from ..security import require_login, verify_csrf
from ..services import settings_service as S
from ..services import traffic as T
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/traffic", response_class=HTMLResponse)
def traffic_page(request: Request, db: Session = Depends(get_db)):
    posts = db.query(Post).order_by(Post.id.desc()).limit(60).all()
    social = db.query(SocialPost).order_by(SocialPost.id.desc()).limit(30).all()
    from ..services import mailer
    return page(request, db, "traffic.html", cfg=T.config(db), posts=posts, social=social, subs=db.query(Subscriber).filter(Subscriber.unsubscribed.is_(False)).count(),
                mail_ok=mailer.configured(db) and mailer.customer_enabled(db), site=T.site(db), backend=S.get(db, "host_backend_url", ""),
                last=S.get(db, "traffic_newsletter_last", ""))


@router.post("/traffic/settings", dependencies=[Depends(verify_csrf)])
async def settings(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    for key, field, lo, hi in (("traffic_posts_daily", "posts_daily", 0, 20), ("traffic_social_daily", "social_daily", 0, 20), ("traffic_newsletter_days", "newsletter_days", 1, 60)):
        try:
            S.set_value(db, key, str(max(lo, min(hi, int(str(f.get(field, "")) or 0)))))
        except ValueError:
            pass
    S.set_value(db, "traffic_review_ai", "true" if f.get("review_ai") == "1" else "false")
    S.set_value(db, "traffic_newsletter_on", "true" if f.get("newsletter_on") == "1" else "false")
    S.set_value(db, "content_priority_on", "true" if f.get("priority_on") == "1" else "false")
    S.set_value(db, "social_tg_chat", str(f.get("tg_chat", "")).strip()[:80])
    S.set_value(db, "social_pin_board", str(f.get("pin_board", "")).strip()[:80])
    T.save_secret(db, "social_tg_token_enc", str(f.get("tg_token", "")))  # blank = keep the saved one
    T.save_secret(db, "social_pin_token_enc", str(f.get("pin_token", "")))
    db.commit()
    flash(request, "ok", "Traffic settings save ho gayi.")
    return back("/traffic")


@router.post("/traffic/run", dependencies=[Depends(verify_csrf)])
def run_now(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    database, rt = request.app.state.database, request.app.state.rt

    def go():
        from ..services.job_runner import run_job
        with database.SessionLocal() as s:
            run_job(s, rt, "traffic_run", trigger="manual")
            s.commit()
    background.add_task(go)
    flash(request, "ok", "Traffic agent chal raha hai. Thodi der mein page refresh karo.")
    return back("/traffic")


@router.get("/traffic/post/{pid}", response_class=HTMLResponse)
def preview(pid: int, db: Session = Depends(get_db)):
    p = db.get(Post, pid)
    if p is None:
        raise HTTPException(404)
    return HTMLResponse(T.render_post(db, p), headers={"Cache-Control": "no-store"})


@router.post("/traffic/post/{pid}/{action}", dependencies=[Depends(verify_csrf)])
def post_action(pid: int, action: str, request: Request, db: Session = Depends(get_db)):
    from ..db import utcnow
    p = db.get(Post, pid)
    if p is None or action not in ("publish", "unpublish", "delete"):
        raise HTTPException(404)
    if action == "delete":
        db.query(SocialPost).filter(SocialPost.ref_kind == "post", SocialPost.ref_id == p.id, SocialPost.status == "queued").delete()
        db.delete(p)
    else:
        p.status = "published" if action == "publish" else "draft"
        if action == "publish":
            p.published_at = utcnow()
    db.commit()
    flash(request, "ok", {"publish": "Post publish ho gaya.", "unpublish": "Post draft mein gaya.", "delete": "Post delete ho gaya."}[action])
    return back("/traffic")
