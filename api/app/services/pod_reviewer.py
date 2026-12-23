"""v24.70 Listing Reviewer: every POD listing is checked one by one BEFORE it goes on the website.
Rules always run (own product picture, real catalog product, sane price/margin, clean title + text). When an AI provider is connected the model
also gives a verdict on "genuine product + good design". Failing listings stay hidden drafts with the reason written on them."""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from ..models import Product
from . import settings_service as S

log = logging.getLogger(__name__)


def _need_mockup(cfg) -> bool:
    base = (getattr(cfg, "public_url", "") or "") if cfg is not None else ""
    return base.startswith("https://")  # without an https address no product picture can exist: nothing to demand


def rules(db: Session, p: Product, design=None, cfg=None) -> list[str]:
    from . import pod_publish as PP
    bad: list[str] = []
    img = (p.image_url or "").strip()
    if not img:
        bad.append("product ki photo nahi")
    elif _need_mockup(cfg) and "/shop/mockup/" not in img:
        bad.append("sirf flat design dikh raha hai, product mockup nahi")
    if p.kind != "pod" or not p.supplier_connection_id or not p.supplier_product_id:
        bad.append("asli supplier product se juda nahi")
    if PP.ptype_of(p) == "" and (p.category or "").strip().lower() not in {"", "print on demand"}:
        bad.append("product type pehchana nahi gaya")
    cost, sell = Decimal(str(p.supplier_price or 0)), Decimal(str(p.selling_price or 0))
    if cost <= 0 or sell <= cost:
        bad.append("keemat/margin theek nahi")
    elif sell > cost * 3 + 15:
        bad.append("keemat zaroorat se bahut zyada")
    t = (p.title or "").strip()
    if len(t) < 4 or len(t) > 160:
        bad.append("title ki lambai theek nahi")
    if not (p.description or "").strip():
        bad.append("description khali")
    if design is not None:
        txt = (design.text or "").strip()
        if len(txt) < 2 or len(txt) > 70:
            bad.append("design ka text theek nahi")
    return bad


def ai_verdict(db: Session, p: Product, design=None) -> Optional[tuple[bool, str]]:
    from . import pod_studio
    v = pod_studio._ask(db, "listing_reviewer", "You review one print-on-demand listing before it goes on a US web shop. Approve only a genuine, sellable product with a good, readable design. Reject odd text, misleading product, brand/character look-alikes.",
                        f"Title '{p.title}', type '{p.category}', slogan '{getattr(design, 'text', '')}', price {p.selling_price}. " 'Answer {"approve": true or false, "reason": "short"}.')
    if v is None:
        return None
    return (v.get("approve") is not False, str(v.get("reason", ""))[:120])


def review(db: Session, p: Product, design=None, cfg=None) -> tuple[bool, str]:
    bad = rules(db, p, design, cfg)
    if bad:
        _log(db, p, False, "; ".join(bad))
        return False, "; ".join(bad)
    v = ai_verdict(db, p, design)
    if v is not None and not v[0]:
        _log(db, p, False, "AI: " + v[1])
        return False, "AI: " + v[1]
    return True, ""


def _log(db: Session, p: Product, ok: bool, why: str) -> None:
    from .agents import event
    event(db, "podreviewer", f"{'Pass' if ok else 'Roka'}: {p.title[:60]} - {why}"[:300], "info" if ok else "warn")


def audit_live(db: Session, cfg=None) -> dict:
    """Re-check what is already on the website. A listing that fails is hidden with the reason (never deleted)."""
    from . import pod_publish as PP
    checked = hidden = 0
    for p in db.query(Product).filter(Product.kind == "pod", Product.listing_status == "listed", Product.active.is_(True), Product.manual_override.is_(False)).limit(2000).all():
        checked += 1
        bad = rules(db, p, None, cfg)
        if bad:
            p.listing_status, p.active, p.hidden_reason = "draft", False, "review: " + "; ".join(bad)[:150]
            hidden += 1
    if hidden:
        from .agents import event
        event(db, "podreviewer", f"Reviewer ne {checked} listings dekhi, {hidden} website se hata di (photo/keemat/title mein kami).", "warn")
    db.flush()
    return {"checked": checked, "hidden": hidden}
