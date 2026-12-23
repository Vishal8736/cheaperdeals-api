"""v24.72 POD Autopilot: the POD framework steers itself (setting `pod_autopilot`, ON by default; every decision is written to the live feed).
1. Skips a product type that keeps failing at the suppliers (not in catalog / no variants ...) for 3 days, then tries it again - so ticking all types never makes the agent burn its daily quota on a type nobody supplies.
2. Learns from sales: types and niches that sold in the last 30 days get a head start when the agent picks what to make next.
3. Tunes the daily design count within 2..8 from the recent error rate (calm supplier = +1, many errors = -1)."""
from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Design, Order, OrderItem, PodItem, Product
from . import pod_publish as PP
from . import settings_service as S
from .agents import event

SKIP_KEY = "pod_autopilot_skip"
PERMANENT = ("nahi mila", "stock mein nahi", "variants nahi", "provider nahi", "not found")


def on(db: Session) -> bool:
    return S.get(db, "pod_autopilot", "1") != "0"


def _load(db: Session) -> dict:
    try:
        return json.loads(S.get(db, SKIP_KEY, "") or "{}")
    except ValueError:
        return {}


def skipped(db: Session) -> set[str]:
    """Types paused right now."""
    if not on(db):
        return set()
    now = utcnow().isoformat(timespec="seconds")
    return {t for t, until in _load(db).items() if until > now}


def pause_failing_types(db: Session) -> list[str]:
    now = utcnow()
    skip = _load(db)
    paused = []
    for t in PP.PRODUCT_TYPES:
        rows = db.query(PodItem).filter(PodItem.ptype == t).order_by(PodItem.id.desc()).limit(6).all()
        if len(rows) >= 4 and all(r.status == "error" and any(w in (r.error or "").lower() for w in PERMANENT) for r in rows[:4]) and skip.get(t, "") <= now.isoformat(timespec="seconds"):
            skip[t] = (now + timedelta(days=3)).isoformat(timespec="seconds")
            paused.append(t)
    if paused:
        S.set_value(db, SKIP_KEY, json.dumps(skip))
        event(db, "podautopilot", "Autopilot: ye types 3 din ke liye roke (supplier ke paas nahi mile): " + ", ".join(PP.PRODUCT_TYPES[t]["label"] for t in paused), "warn")
    return paused


def sales(db: Session, days: int = 30) -> tuple[Counter, Counter]:
    """(units sold per ptype, units sold per niche) from real order lines of POD products."""
    cut = utcnow() - timedelta(days=days)
    by_t: Counter = Counter()
    by_n: Counter = Counter()
    for it, p in db.query(OrderItem, Product).join(Product, Product.id == OrderItem.product_id).join(Order, Order.id == OrderItem.order_id).filter(Product.kind == "pod", Order.created_at >= cut).all():
        t = PP.ptype_of(p)
        if t:
            by_t[t] += int(it.quantity or 1)
        base = (p.title or "").split(" - ")[0].strip().lower()
        d = db.query(Design).filter(Design.text.ilike(base)).first() if base else None
        if d is not None and d.niche:
            by_n[d.niche] += int(it.quantity or 1)
    return by_t, by_n


def type_bonus(db: Session) -> dict[str, int]:
    return {t: 2 * n for t, n in sales(db)[0].items()} if on(db) else {}


def winner_niche(db: Session, niches: list[str]) -> str | None:
    if not on(db):
        return None
    by_n = sales(db)[1]
    for n, _ in by_n.most_common():
        if n in niches:
            return n
    return None


def tune_daily(db: Session) -> int | None:
    cut = utcnow() - timedelta(days=3)
    rows = db.query(PodItem).filter(PodItem.created_at >= cut).all()
    if len(rows) < 10:
        return None
    bad = sum(1 for r in rows if r.status == "error") / len(rows)
    try:
        cur = int(S.get(db, "pod_daily", "4") or 4)
    except ValueError:
        cur = 4
    new = cur + 1 if bad < 0.15 else cur - 1 if bad > 0.4 else cur
    new = max(2, min(8, new))
    if new != cur:
        S.set_value(db, "pod_daily", str(new))
        event(db, "podautopilot", f"Autopilot: roz ke designs {cur} -> {new} (pichle 3 din mein {int(bad * 100)}% fail).", "info")
        return new
    return None


def run(db: Session) -> dict:
    if not on(db):
        return {"on": False}
    return {"on": True, "paused": pause_failing_types(db), "daily": tune_daily(db)}
