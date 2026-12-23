"""POD Care agent (v24.54): the housekeeping that keeps the POD business running 24x7 without anyone looking at it.

Every run (every 6 hours, a few small steps, each capped so it is gentle on the database and never calls a supplier):
1. listings stuck "pending" for 2+ hours are turned into retryable errors (the POD agent's retry then picks them up, paced by the rate-limit guard);
2. old POD products still carrying a supplier category get their type label (T-shirt, Mug ...) so shipping and reports know them;
3. the stored picture of old designs is dropped to save database space (lettering/motif designs are drawn again on demand, AI art is never dropped);
4. POD products that never sold in N days are hidden from the shop (set back to draft, not deleted; setting pod_hide_dead_days, 0 = never);
5. POD orders waiting too long are reported."""
from __future__ import annotations

import json
import logging
from datetime import timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import (Alert, FAILED_MANUAL, FAILED_RETRY, PENDING_APPROVAL, RECEIVED, VALIDATED, Design, Order, OrderItem, PodItem, Product)
from . import pod_publish as PP
from . import settings_service as S
from .agents import event

CAP = 40  # per step per run


def _int(db: Session, key: str, default: int) -> int:
    try:
        return max(0, int(S.get(db, key, str(default)) or default))
    except ValueError:
        return default


def unstick(db: Session) -> int:
    n = 0
    for it in db.query(PodItem).filter(PodItem.status == "pending", PodItem.created_at < utcnow() - timedelta(hours=2)).limit(CAP).all():
        it.status, it.error = "error", "Supplier se jawab nahi aaya (atka hua), dobara try hoga."
        n += 1
    return n


def tag_types(db: Session) -> int:
    labels = {t["label"] for t in PP.PRODUCT_TYPES.values()}
    by_title = {}
    for ptype, title in db.query(PodItem.ptype, PodItem.title).filter(PodItem.ptype != "").all():
        by_title.setdefault((title or "").strip().lower(), ptype)
    n = 0
    for p in db.query(Product).filter(Product.kind == "pod").limit(500).all():
        if p.category in labels:
            continue
        t = by_title.get((p.title or "").strip().lower())
        if t in PP.PRODUCT_TYPES:
            p.category = PP.PRODUCT_TYPES[t]["label"]
            n += 1
            if n >= CAP:
                break
    return n


def compact_designs(db: Session) -> int:
    days = _int(db, "pod_compact_days", 14)
    if not days:
        return 0
    n = 0
    q = db.query(Design).filter(Design.created_at < utcnow() - timedelta(days=days), Design.source.in_(("builtin", "motif")), func.length(Design.png) > 0).order_by(Design.id).limit(CAP)
    for d in q.all():
        d.png = b""
        n += 1
    return n


def hide_dead(db: Session) -> int:
    days = _int(db, "pod_hide_dead_days", 45)
    if not days:
        return 0
    cut = utcnow() - timedelta(days=days)
    sold = {r[0] for r in db.query(OrderItem.product_id).filter(OrderItem.product_id.isnot(None)).distinct()}
    n = 0
    from .pod_manager import born
    for p in db.query(Product).filter(Product.kind == "pod", Product.listing_status == "listed", Product.manual_override.is_(False)).limit(500).all():
        b = born(p)
        if p.id in sold or b is None or b >= cut:
            continue
        p.listing_status = "draft"
        n += 1
        if n >= CAP // 4:
            break
    return n


def _review_live(db: Session, cfg=None) -> int:
    try:
        from . import pod_reviewer
        return pod_reviewer.audit_live(db, cfg)["hidden"]
    except Exception as e:  # never break POD care
        logging.getLogger(__name__).warning("live review skipped: %s", e)
        return 0


def _autopilot(db: Session) -> dict:
    try:
        from . import pod_autopilot
        return pod_autopilot.run(db)
    except Exception as e:
        logging.getLogger(__name__).warning("autopilot skipped: %s", e)
        return {}


def relist_drafts(db: Session, rt) -> int:
    """v24.55: POD products stuck as drafts because their first activation failed (supplier lookup) get listed from the cost saved at import.
    Products hidden for not selling (older than pod_hide_dead_days) and manual ones are left alone."""
    if rt is None:
        return 0
    from . import autocatalog
    from .pod_manager import born
    days = _int(db, "pod_hide_dead_days", 45)
    cut = utcnow() - timedelta(days=days) if days else None
    n = 0
    for p in db.query(Product).filter(Product.kind == "pod", Product.listing_status == "draft", Product.manual_override.is_(False), Product.active.is_(True),
                                      Product.supplier_price > 0).order_by(Product.id).limit(200).all():
        b = born(p)
        if cut is not None and b is not None and b < cut:
            continue
        from . import pod_reviewer
        if pod_reviewer.rules(db, p, None, None):  # v24.70: a draft that fails the review is not listed
            continue
        try:
            ok, _ = autocatalog._activate(db, rt, rt.supplier_for(p.supplier_connection_id), p)
        except Exception:
            continue
        n += 1 if ok else 0
        if n >= CAP // 4:
            break
    return n


def clean_alerts(db: Session) -> int:
    """v24.55: the old per-product 'could not read supplier data' alerts of POD products that are on the website now are closed (up to 1500 per run)."""
    listed = {p.id for p in db.query(Product.id).filter(Product.kind == "pod", Product.listing_status == "listed").all()}
    existing = {r[0] for r in db.query(Product.id).all()}  # v24.64: an alert about a product that no longer exists can never be fixed: close it
    n = 0
    for a in db.query(Alert).filter(Alert.resolved.is_(False), Alert.source == "stock_sync", Alert.dedupe_key.like("ss-%")).limit(1500).all():
        key = a.dedupe_key[3:]
        if key.isdigit() and (int(key) in listed or int(key) not in existing):
            a.resolved = True
            n += 1
    from . import mode as _mode
    if not _mode.is_on(db, "dropship"):  # v24.68: "CJ wallet low" means nothing while dropshipping is OFF
        for a in db.query(Alert).filter(Alert.resolved.is_(False), Alert.source == "supplier", Alert.message.like("CJ wallet mein sirf%")).all():
            a.resolved = True
            n += 1
    return n


_DOUBLE = __import__("re").compile(r"^(?P<a>.+?) - (?P=a)(?P<rest> / .*)?$")


def repair_titles(db: Session) -> int:
    """v24.68: titles doubled by the old Printful connector ('X - T-shirt - X - T-shirt / Tan / XS') become 'X - T-shirt / Tan / XS'."""
    n = 0
    for p in db.query(Product).filter(Product.kind == "pod", Product.title.like("% - %")).all():
        m = _DOUBLE.match(p.title)
        if m:
            p.title = (m.group("a") + (m.group("rest") or ""))[:255]
            n += 1
    return n


def waiting_orders(db: Session) -> int:
    cut = utcnow() - timedelta(hours=24)
    q = (db.query(Order.id).join(OrderItem, OrderItem.order_id == Order.id).join(Product, Product.id == OrderItem.product_id)
         .filter(Product.kind == "pod", Order.created_at < cut, Order.status.in_((RECEIVED, VALIDATED, PENDING_APPROVAL, FAILED_RETRY, FAILED_MANUAL))).distinct())
    return q.count()


def _guard(db: Session) -> int:
    from . import pod_guard
    try:
        return pod_guard.fix(db)["hidden"]
    except Exception:
        return 0


def run(db: Session, rt=None, cfg=None) -> dict:
    if S.get_bool(db, "paused"):
        return {"paused": True}
    from . import catalog as _cat
    _cat.backfill_pod_kind(db)
    res = {"unstuck": unstick(db), "tagged": tag_types(db), "compacted": compact_designs(db), "hidden": hide_dead(db), "relisted": relist_drafts(db, rt), "alerts_closed": clean_alerts(db), "orders_waiting": waiting_orders(db), "dupes_hidden": _guard(db), "titles_fixed": repair_titles(db), "reviewed": _review_live(db, cfg), "autopilot": _autopilot(db)}
    S.set_value(db, "pod_care_report", json.dumps({**res, "at": utcnow().isoformat(timespec="seconds")}))
    if res["hidden"]:
        event(db, "podcare", f"{res['hidden']} POD product ({_int(db, 'pod_hide_dead_days', 45)}+ din se bina bikri) shop se hataye gaye (draft; wapas listed kar sakte ho).", "info")
    if res["dupes_hidden"]:
        event(db, "podcare", f"Listing Guard: ek hi design {res['dupes_hidden']} baar dobara listed tha, extra copy shop se hata di (draft; pehli wali rakhi).", "ok")
    if res["relisted"]:
        event(db, "podcare", f"{res['relisted']} atke hue POD product website par laga diye.", "ok")
    if res["orders_waiting"]:
        event(db, "podcare", f"{res['orders_waiting']} POD order 24 ghante se zyada se atke hain (Orders/Approvals page dekho).", "warn")
    if res["unstuck"] or res["tagged"] or res["compacted"]:
        event(db, "podcare", f"Safai: {res['unstuck']} atki listing retry ke liye, {res['tagged']} product ko type label, {res['compacted']} purane design ki jagah khaali ki.", "ok")
    return res
