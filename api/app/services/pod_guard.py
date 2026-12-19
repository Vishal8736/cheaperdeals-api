"""POD Listing Guard (v24.66): one design = one product, listed once.

Two jobs:
1. before a design is made: `used(db, text)` says whether the same slogan (ignoring case, punctuation, "the/a" and spacing) already exists;
2. after: `scan` / `fix` find the SAME design listed as more than one store product (or on more than one product type), keep the oldest and hide
   the others (draft + inactive, never deleted; products with orders or manual_override are never touched).
A product's design is read from its title ("<Slogan> - <Type> [/ colour / size]"); colour/size variants of ONE supplier product are one listing, not a repeat."""
from __future__ import annotations

import re
from collections import defaultdict

from sqlalchemy.orm import Session

from ..models import Design, OrderItem, Product
from . import pod_publish as PP

_STOP = {"the", "a", "an"}


def norm(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return " ".join(w for w in words if w not in _STOP)


def design_of(title: str) -> str:
    """'Class Is In Session - Mug / White / 12 oz' -> 'class is in session'."""
    head = (title or "").split(" - ")[0] if " - " in (title or "") else (title or "")
    return norm(head.split(" / ")[0])


def used(db: Session, text: str) -> bool:
    n = norm(text)
    return bool(n) and any(norm(r[0]) == n for r in db.query(Design.text).all())


def _listing_key(p: Product) -> str:
    """One supplier product = one listing. Printful/Printify store each colour/size as '<product id>:<variant id>', so only the part before ':' identifies the product
    (v24.69: v24.66 used the whole string and treated every size/colour as a separate repeat of the design)."""
    return f"{p.supplier_connection_id}:{(p.supplier_product_id or p.sku or str(p.id)).split(':')[0]}"


def scan(db: Session) -> list[dict]:
    """[{design, keep: product id, extra: [product ids]}] for every design that is visible on the shop more than once."""
    from . import catalog
    catalog.backfill_pod_kind(db)
    by: dict[str, dict[str, list[Product]]] = defaultdict(lambda: defaultdict(list))
    for p in db.query(Product).filter(Product.kind == "pod", Product.active.is_(True), Product.listing_status == "listed").order_by(Product.id).all():
        d = design_of(p.title)
        if d:
            by[d][_listing_key(p)].append(p)
    out = []
    for d, listings in by.items():
        if len(listings) < 2:
            continue
        ordered = sorted(listings.values(), key=lambda ps: ps[0].id)
        out.append({"design": d, "keep": ordered[0][0].id, "extra": [p.id for ps in ordered[1:] for p in ps]})
    return out


def restore_variants(db: Session) -> int:
    """v24.69: bring back colour/size variants the v24.66 guard hid by mistake: a plain hidden (draft, inactive) POD row whose sibling variant of the same supplier
    product is on the shop. Rows hidden for stock/price/manual reasons are left alone."""
    live = {_listing_key(p) for p in db.query(Product).filter(Product.kind == "pod", Product.active.is_(True), Product.listing_status == "listed").all()}
    n = 0
    for p in db.query(Product).filter(Product.kind == "pod", Product.active.is_(False), Product.listing_status == "draft", Product.auto_hidden.is_(False), Product.manual_override.is_(False)).all():
        if not p.hidden_reason and _listing_key(p) in live and p.supplier_product_id and ":" in p.supplier_product_id:
            p.listing_status, p.active = "listed", True
            n += 1
    db.flush()
    return n


def fix(db: Session, limit: int = 200) -> dict:
    restored = restore_variants(db)
    used_ids = {r[0] for r in db.query(OrderItem.product_id).filter(OrderItem.product_id.isnot(None)).distinct().all()}
    groups = scan(db)
    hidden = kept = 0
    for g in groups:
        for pid in g["extra"]:
            p = db.get(Product, pid)
            if p is None:
                continue
            if p.manual_override or p.id in used_ids:
                kept += 1
                continue
            if hidden >= limit:
                break
            p.listing_status, p.active, p.hidden_reason = "draft", False, "listing_guard"
            hidden += 1
    db.flush()
    return {"groups": len(groups), "hidden": hidden, "kept": kept, "restored": restored}
