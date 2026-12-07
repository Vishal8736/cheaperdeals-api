"""Public blog pages (real HTML for search engines), sitemap, robots and the newsletter unsubscribe link (v23). No login."""
from __future__ import annotations

import html

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from sqlalchemy.orm import Session

from ..models import Post
from ..services import mode as MODE
from ..services import pageviews, shop, traffic
from .deps import get_db
from .shop_api import _who

router = APIRouter(prefix="/shop")
EDGE = {"Cache-Control": "public, max-age=60, s-maxage=600, stale-while-revalidate=3600"}


def _biz(v: str) -> str:
    return v if v in ("affiliate", "pod", "dropship", "ebook", "shop", "content") else ""


@router.get("/blog", response_class=HTMLResponse)
def blog(db: Session = Depends(get_db)):
    return HTMLResponse(traffic.render_index(db), headers=EDGE)


@router.get("/blog/{slug}", response_class=HTMLResponse)
def blog_post(slug: str, request: Request, db: Session = Depends(get_db)):
    p = db.query(Post).filter(Post.slug == slug, Post.status == "published").first()
    if p is None or not MODE.is_on(db, p.biz):
        raise HTTPException(404, "Post nahi mila")
    pageviews.record_hit(db, request.app.state.cfg, f"blog:{slug}", p.biz)
    return HTMLResponse(traffic.render_post(db, p), headers=EDGE)


@router.get("/sitemap.xml")
def sitemap(biz: str = "", db: Session = Depends(get_db)):
    return Response(traffic.sitemap(db, _biz(biz)), media_type="application/xml", headers=EDGE)


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots(biz: str = "", db: Session = Depends(get_db)):
    return PlainTextResponse(traffic.robots(db, _biz(biz)), headers=EDGE)


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe(request: Request, e: str = "", t: str = "", db: Session = Depends(get_db)):
    if shop.rate_limited(_who(request) + ":unsub", 20):
        return HTMLResponse("<p>Thoda ruko.</p>", status_code=429)
    ok = traffic.unsubscribe(db, e, t)
    db.commit()
    msg = f"{html.escape(e)} ko hata diya gaya hai. Ab humse emails nahi aayenge." if ok else "Ye link sahi nahi hai ya purana ho gaya."
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><body style='font:17px system-ui;max-width:560px;margin:40px auto;padding:0 16px'><h1>Unsubscribe</h1><p>{msg}</p>",
                        status_code=200 if ok else 400, headers={"Cache-Control": "no-store"})
