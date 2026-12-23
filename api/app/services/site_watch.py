"""v24.70 Site Auditor + Site Guard (two agents, one job `site_watch_run`).
Auditor: looks at what the website shows (picture, price, margin, duplicates, empty text) and hides what is clearly broken.
Guard: checks the security set-up of this server (secret key, https, production mode, private gate, CORS, admin password) and tells what to fix.
Both only READ settings/config and write events; the Guard never changes security settings by itself."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from ..models import Product
from .agents import event


def audit(db: Session, cfg=None) -> dict:
    rows = db.query(Product).filter(Product.listing_status == "listed", Product.active.is_(True)).limit(5000).all()
    issues: dict[str, int] = {"no_image": 0, "bad_price": 0, "loss": 0, "no_text": 0, "dupes": 0}
    seen: set[tuple] = set()
    hidden = 0
    for p in rows:
        sell, cost = Decimal(str(p.selling_price or 0)), Decimal(str(p.supplier_price or 0))
        broken = False
        if not (p.image_url or "").strip():
            issues["no_image"] += 1
            broken = True
        if sell <= 0:
            issues["bad_price"] += 1
            broken = True
        elif cost > 0 and sell < cost:
            issues["loss"] += 1
            broken = True
        if not (p.description or "").strip():
            issues["no_text"] += 1
        key = ((p.title or "").strip().lower(), p.supplier_connection_id, p.supplier_product_id)
        if key in seen:
            issues["dupes"] += 1
            broken = True
        seen.add(key)
        if broken and not p.manual_override:
            p.listing_status, p.active, p.hidden_reason = "draft", False, "site_auditor"
            hidden += 1
    db.flush()
    total = sum(issues.values())
    event(db, "siteauditor", f"Website audit: {len(rows)} listings dekhi, {total} kami mili, {hidden} hata di. {issues}", "warn" if total else "info")
    return {"checked": len(rows), "hidden": hidden, **issues}


def guard(db: Session, cfg) -> dict:
    found: list[str] = []
    ok: list[str] = []

    def chk(good: bool, good_msg: str, bad_msg: str) -> None:
        (ok if good else found).append(good_msg if good else bad_msg)

    chk(len(cfg.secret_key or "") >= 32, "SECRET_KEY lamba hai", "SECRET_KEY 32 akshar se chhota: lamba random banao")
    chk(bool(cfg.is_prod), "production mode ON", "APP_ENV production nahi hai")
    chk((cfg.public_url or "").startswith("https://"), "https address", "PUBLIC_URL https nahi hai")
    chk(bool(cfg.private_gate), "private gate ON (admin chhupa hai)", "PRIVATE_GATE band: admin panel sab ko dikh sakta hai")
    chk("*" not in (cfg.shop_origins or ""), "CORS wildcard nahi", "SHOP_ORIGINS mein * hai: sirf apni website likho")
    chk(bool(cfg.admin_password_hash) or len(cfg.admin_password or "") >= 12, "admin password mazboot", "admin password 12 akshar se chhota ya hash nahi")
    chk(len(cfg.internal_api_key or "") >= 32, "INTERNAL_API_KEY lamba hai", "INTERNAL_API_KEY 32 akshar se chhota")
    try:
        import resource
        mem = f", memory ~{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MB"
    except Exception:  # Windows has no resource module
        mem = ""
    event(db, "siteguard", f"Security check: {len(ok)} theek, {len(found)} sudhaar chahiye{mem}" + (": " + "; ".join(found) if found else ""), "warn" if found else "info")
    return {"ok": ok, "fix": found}


def run(db: Session, cfg=None) -> dict:
    a = audit(db, cfg)
    g = guard(db, cfg) if cfg is not None else {"ok": [], "fix": []}
    return {"audit": a, "guard": g}
