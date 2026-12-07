"""Self-hosted page views (v24): our own free counter for the blog pages that bring search traffic - no Google Analytics, Plausible
or any outside service, no cookies, no personal data. One row per (day, path); a view only increments a number. Scope is the blog
only (the storefront itself is a single-page app, so a "page" there is not a separate request we can see)."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..models import PageHit


def today_str(cfg) -> str:
    from . import ops
    return ops.today_local(cfg)


def record_hit(db: Session, cfg, path: str, biz: str = "") -> None:
    day = today_str(cfg)
    row = db.query(PageHit).filter(PageHit.day == day, PageHit.path == path).first()
    if row is None:
        db.add(PageHit(day=day, path=path[:160], biz=biz[:12], count=1))
    else:
        row.count += 1
    try:
        db.commit()
    except Exception:
        db.rollback()  # a view counter must never break the page it is counting


def summary(db: Session, cfg, days: int = 30) -> dict:
    from . import ops
    cutoff = (datetime.strptime(ops.today_local(cfg), "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = db.query(PageHit).filter(PageHit.day >= cutoff).all()
    total = sum(r.count for r in rows)
    by_path: dict[str, int] = {}
    for r in rows:
        by_path[r.path] = by_path.get(r.path, 0) + r.count
    top = sorted(by_path.items(), key=lambda kv: -kv[1])[:10]
    return {"total": total, "top": [{"path": p, "views": n} for p, n in top], "days": days}


# ---- performance-based priority (v24.4, opt-in: see traffic/video_agent/ads_planner's content_priority_on) ---------------
def product_scores(db: Session, days: int = 30) -> dict[int, float]:
    """A rough 'how well is this product doing' score per product id, from our own data only: recent blog page views
    (this product's Post, via PageHit) plus units actually sold (OrderItem x Order). A sale counts far more than a view -
    it is a much stronger signal. A product with no history yet scores 0; that does not mean it is bad, just that it
    has not had a turn - rank_products() below makes sure it still gets one."""
    from sqlalchemy import func

    from ..models import Order, OrderItem, Post
    cutoff_day = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    scores: dict[int, float] = {}
    by_slug: dict[str, int] = {}
    for h in db.query(PageHit).filter(PageHit.day >= cutoff_day, PageHit.path.like("blog:%")).all():
        slug = h.path.split(":", 1)[1]
        by_slug[slug] = by_slug.get(slug, 0) + h.count
    if by_slug:
        for post in db.query(Post).filter(Post.slug.in_(list(by_slug.keys())), Post.product_id.isnot(None)).all():
            scores[post.product_id] = scores.get(post.product_id, 0.0) + float(by_slug.get(post.slug, 0))
    cutoff_dt = datetime.utcnow() - timedelta(days=days)
    sold = (db.query(OrderItem.product_id, func.sum(OrderItem.quantity))
              .join(Order, Order.id == OrderItem.order_id)
              .filter(Order.created_at >= cutoff_dt, OrderItem.product_id.isnot(None))
              .group_by(OrderItem.product_id).all())
    for pid, qty in sold:
        scores[pid] = scores.get(pid, 0.0) + float(qty or 0) * 10.0
    return scores


def rank_products(db: Session, products: list, days: int = 30) -> list:
    """Reorder an already-fetched product list so the best performers (views + sales, see product_scores) come first.
    Ties - including every product with no history yet - keep their original newest-first order, so a brand-new product
    still gets picked soon instead of being starved forever by whatever is already popular."""
    if not products:
        return products
    scores = product_scores(db, days)
    order = {p.id: i for i, p in enumerate(products)}  # original position, used as a stable tie-breaker (newest-first in, so lower i = newer)
    return sorted(products, key=lambda p: (-scores.get(p.id, 0.0), order[p.id]))
