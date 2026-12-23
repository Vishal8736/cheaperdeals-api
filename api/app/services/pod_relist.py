"""v24.62: "Dobara list karo" - POD products ko hata kar supplier ke bane hue items se naye sire se list karna.

Safety: only kind=='pod' rows, never manual_override ones, and never a product that has an order line (order history must keep its product).
Those kept rows stay exactly as they are. A backup is taken first (SQLite file copy; on Postgres a JSON export file)."""
from __future__ import annotations

import logging

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..db import Base
from ..models import Connection, Design, OrderItem, PodItem, Product
from . import pod_publish as PP

log = logging.getLogger("cheapedeal.pod_relist")


def _children() -> list:
    out = []
    for t in Base.metadata.tables.values():
        if t.name in ("order_items", "products"):
            continue
        for fk in t.foreign_keys:
            if fk.column.table.name == "products":
                out.append((t, fk.parent))
    return out


def removable(db: Session) -> tuple[list[Product], int, int]:
    """(products that can be removed, kept because of orders, kept because manual)"""
    from . import catalog as _cat
    _cat.backfill_pod_kind(db)  # older imports were saved as dropship
    used = {r[0] for r in db.query(OrderItem.product_id).filter(OrderItem.product_id.isnot(None)).distinct().all()}
    can, kept_o, kept_m = [], 0, 0
    for p in db.query(Product).filter(Product.kind == "pod").all():
        if p.manual_override:
            kept_m += 1
        elif p.id in used:
            kept_o += 1
        else:
            can.append(p)
    return can, kept_o, kept_m


def backup(cfg, db: Session) -> str:
    """SQLite: file copy. Postgres: gzip JSON export next to the other backups. Returns the file name ('' if none could be made)."""
    from . import ops
    p = ops.backup_now(cfg)
    if p:
        return p.name
    import gzip, json
    from datetime import datetime
    from pathlib import Path
    from sqlalchemy.orm import sessionmaker
    d = ops.backup_dir(cfg) or Path("backups")
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"pod-relist-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json.gz"

    class _DB:
        SessionLocal = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    with gzip.open(f, "wt") as fh:
        json.dump(ops.export_json(_DB), fh, default=str)
    return f.name


def _remove(db: Session, products: list[Product]) -> None:
    ids = [p.id for p in products]
    if not ids:
        return
    for t, col in _children():
        db.execute(delete(t).where(col.in_(ids)))
    db.execute(delete(Product).where(Product.id.in_(ids)))
    db.expire_all()


def run(db: Session, rt, cfg, limit: int = 40) -> dict:
    """Relist up to `limit` POD items per call (the supplier is rate limited); press again for the rest."""
    from .agents import event
    can, kept_o, kept_m = removable(db)
    by_item: dict[int, list[int]] = {}
    items = db.query(PodItem).filter(PodItem.status.in_(("listed", "created"))).order_by(PodItem.id).all()
    for it in items:
        if not it.provider_ref:
            continue
        ids = [p.id for p in can if p.supplier_connection_id == it.connection_id and it.provider_ref in (p.supplier_product_id or "")]
        if ids:
            by_item[it.id] = ids
    total = len(by_item)
    done = failed = removed = 0
    for it in items:
        if done + failed >= limit:
            break
        ids = by_item.get(it.id)
        if not ids:
            continue
        conn, design = db.get(Connection, it.connection_id), db.get(Design, it.design_id)
        if conn is None:
            continue
        _remove(db, db.query(Product).filter(Product.id.in_(ids)).all())
        removed += len(ids)
        by_item.pop(it.id)
        it = db.get(PodItem, it.id)
        it.status = "pending"
        db.commit()
        try:
            PP._bring_to_store(db, rt, conn, it, design, cfg)
        except Exception as e:  # one bad item must not stop the run
            it.error = f"relist: {str(e)[:300]}"
        if it.status == "listed":
            done += 1
        else:
            failed += 1
            if it.status == "pending":
                it.status = "created"
        db.commit()
    event(db, "pod", f"Dobara listing: {done} item list hue, {failed} baad mein, {removed} purani rows hatayi, {kept_o} order-history wali rakhi, baaki {len(by_item)}", "ok" if not failed else "warn")
    db.commit()
    return {"relisted": done, "failed": failed, "removed": removed, "kept_orders": kept_o, "kept_manual": kept_m, "left": len(by_item), "total": total}


def refresh_dropship(db: Session, rt, limit: int = 20) -> dict:
    """v24.62: the dropship equivalent. Dropship products are NOT deleted (they cannot be rebuilt from a stored supplier item the way POD items can,
    and a delete + search would burn CJ's rate limit): each product's real supplier stock/price is re-read and it is re-published. Oldest-synced first."""
    from . import autocatalog
    from .agents import event
    from ..db import utcnow
    q = db.query(Product).filter(Product.kind == "dropship", Product.active.is_(True), Product.manual_override.is_(False),
                                 Product.supplier_connection_id.isnot(None), Product.supplier_vid != "").order_by(Product.last_synced_at.asc().nullsfirst(), Product.id).limit(limit)
    ok = bad = 0
    for p in q.all():
        try:
            good, _ = autocatalog._activate(db, rt, rt.supplier_for(p.supplier_connection_id), p)
        except Exception:
            good = False
        ok += 1 if good else 0
        bad += 0 if good else 1
        db.commit()
    event(db, "lister", f"Dropship dobara listing: {ok} list/refresh hue, {bad} nahi hue", "ok" if not bad else "warn")
    db.commit()
    return {"ok": ok, "bad": bad}


def reset_pod(db: Session, cfg) -> dict:
    from . import catalog as _cat
    _cat.backfill_pod_kind(db)
    """v24.64: POD framework starts again from zero. Backup first. Every POD product without an order line and not hand-managed is deleted; one that has an
    order (or is manual) is only hidden from the website, so order history stays intact. Designs and design-items are cleared too (new ones are made by the agent).
    Products created earlier at Printful stay in the Printful account (this project has no delete call for them): remove them there if you do not want them."""
    from .agents import event
    from ..models import Alert
    name = backup(cfg, db)
    can, kept_o, kept_m = removable(db)
    _remove(db, can)
    hidden = 0
    for p in db.query(Product).filter(Product.kind == "pod").all():
        p.listing_status, p.active = "draft", False
        hidden += 1
    n_items = db.query(PodItem).delete()
    n_des = db.query(Design).delete()
    ids = {r[0] for r in db.query(Product.id).all()}
    closed = 0
    for a in db.query(Alert).filter(Alert.resolved.is_(False), Alert.source == "stock_sync", Alert.dedupe_key.like("ss-%")).limit(5000).all():
        k = a.dedupe_key[3:]
        if k.isdigit() and int(k) not in ids:
            a.resolved = True
            closed += 1
    event(db, "pod", f"POD reset: {len(can)} products hataye, {hidden} (order/manual wale) chhupaye, {n_des} designs aur {n_items} items saaf, {closed} purane alerts band. Backup: {name or 'nahi'}", "warn")
    db.commit()
    return {"removed": len(can), "hidden": hidden, "designs": n_des, "items": n_items, "alerts": closed, "backup": name}


RESET_FLAG = "pod_reset_v2470_done"


def reset_once(db: Session, cfg) -> dict:
    """v24.70: on the first start of this version the POD framework starts from zero (owner asked: old listings out, POD works fresh).
    Runs exactly once (flag), backup first, rows with orders/manual are only hidden. Nothing happens on a brand-new empty install except setting the flag."""
    from . import settings_service as S
    if S.get(db, RESET_FLAG, "") == "1":
        return {"done": False}
    S.set_value(db, RESET_FLAG, "1")
    has = db.query(Product).filter(Product.kind == "pod").count() or db.query(Design).count()
    db.commit()
    if not has:
        return {"done": False, "empty": True}
    res = reset_pod(db, cfg)
    return {"done": True, **(res if isinstance(res, dict) else {})}
