"""v24.71 extra store agents (one job `store_agents_run`, every 6 h):
- SEO agent: gives every POD listing a clear US search-style opening line (what it is + who it is for), without inventing facts.
- Price Watch: keeps POD prices at the cheap rule (cost + pod_cheap_pct + shipping) when the supplier cost changes; never touches hand-priced products.
- Returns Watch: which product type / design comes back most (needs >= 3 returns before it says anything).
- Backup Check: opens the newest SQLite backup and runs integrity_check, so a backup that cannot be restored is noticed.
All read/write only inside our own database; none of them calls an outside service."""
from __future__ import annotations

import sqlite3
from collections import Counter
from decimal import Decimal, ROUND_FLOOR

from sqlalchemy.orm import Session

from ..models import OrderItem, Product, ReturnCase
from . import pod_publish as PP
from .agents import event


def seo(db: Session) -> int:
    n = 0
    for p in db.query(Product).filter(Product.kind == "pod", Product.listing_status == "listed", Product.manual_override.is_(False)).limit(1500).all():
        t = PP.ptype_of(p)
        if not t or not (p.description or "").strip():
            continue
        what = PP.PRODUCT_TYPES[t]["label"].split(" (")[0].lower()
        base = p.title.split(" / ")[0].split(" - ")[0].strip()
        lead = f"{base} {what} - a unique gift idea, printed on demand and shipped to the USA."
        if lead.lower() in p.description.lower() or "printed on demand" in p.description.lower()[:140]:
            continue
        p.description = (lead + "\n" + p.description)[:1200]
        n += 1
    db.flush()
    return n


def price_watch(db: Session) -> int:
    from . import pricing
    pct = PP.cheap_markup(db)
    fixed = 0
    for p in db.query(Product).filter(Product.kind == "pod", Product.listing_status == "listed", Product.manual_override.is_(False), Product.supplier_price > 0).limit(1500).all():
        t = PP.ptype_of(p)
        ship = PP.ship_estimate(db, t) if (t and PP.ship_mode(db) == "free") else Decimal("0")
        want = pricing.sell_price(Decimal(str(p.supplier_price)), pct, "99") + ship
        floor = Decimal(str(p.supplier_price)) * (1 + Decimal(str(p.min_margin_pct or 8)) / 100)
        cur = Decimal(str(p.selling_price))
        if cur < floor or abs(cur - want) / want > Decimal("0.05") and cur > want:  # too low (loss risk) or clearly dearer than the cheap rule
            p.selling_price = max(want, floor).quantize(Decimal("0.01"))
            fixed += 1
    db.flush()
    return fixed


def returns_watch(db: Session) -> dict:
    rows = db.query(ReturnCase).limit(2000).all()
    kinds: Counter = Counter()
    for r in rows:
        for it in db.query(OrderItem).filter(OrderItem.order_id == r.order_id).all():
            p = db.get(Product, it.product_id) if it.product_id else None
            kinds[(p.category if p else "") or "other"] += 1
    top = [(k, v) for k, v in kinds.most_common(3) if v >= 3]
    if top:
        event(db, "storeagents", "Returns Watch: zyada wapas aane wale type: " + ", ".join(f"{k} ({v})" for k, v in top), "warn")
    return {"returns": len(rows), "top": top}


def backup_check(db: Session, cfg) -> str:
    from . import ops
    d = ops.backup_dir(cfg) if cfg is not None else None
    if d is None or not d.exists():
        return "no-backups"
    files = sorted(d.glob("*.db"), key=lambda f: f.stat().st_mtime)
    if not files:
        return "no-backups"
    try:
        c = sqlite3.connect(f"file:{files[-1]}?mode=ro", uri=True)
        try:
            ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            c.close()
    except sqlite3.Error:
        ok = False
    event(db, "storeagents", f"Backup check: {files[-1].name} {'theek hai' if ok else 'KHARAB hai - naya backup banao'}", "info" if ok else "error")
    return "ok" if ok else "bad"


def run(db: Session, cfg=None) -> dict:
    res = {"seo": seo(db), "priced": price_watch(db), "returns": returns_watch(db)["returns"], "backup": backup_check(db, cfg)}
    event(db, "storeagents", f"Store agents: {res['seo']} descriptions sudhari, {res['priced']} keematein theek, backup {res['backup']}", "info")
    return res
