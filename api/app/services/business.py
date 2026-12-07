"""The business switchboard (v20, websites merged in v24.11): one place to see and switch the businesses that run side by side. Each business has its own ON/OFF
and its own agents; switching a business off puts only ITS agents to sleep, the others keep going. Websites are grouped into 2 merged sites instead of one
per business: 'shop' (dropship + print-on-demand, same cart/checkout) and 'content' (affiliate + ebook, both content/blog-traffic driven, no cart)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import BrowserTask, Connection, Design, Ebook, EbookOrder, Order, OrderItem, Product
from . import mode as MODE
from . import settings_service as S


@dataclass(frozen=True)
class Biz:
    key: str
    label: str
    blurb: str
    page: str
    api: str
    built: bool = True


BUSINESSES = [
    Biz("affiliate", "Affiliate marketing", "Partner products dikhte hain, 'Buy at' se merchant par bhejte hain, kamai network ki API se aati hai.", "/programs", "Awin, impact, CJ, Amazon, eBay ... ki API"),
    Biz("pod", "Print-on-demand", "Designs yahan bante hain, Printful/Printify par product banta hai, store par lagta hai; print aur shipping wo karte hain.", "/pod", "Printful / Printify API"),
    Biz("dropship", "Dropshipping", "Supplier (CJ) se product, customer ka order supplier ko jata hai. Bina API wali sites ke liye Obscura browser agent product pages padhta hai.", "/catalog", "CJ API + Obscura browser agent (/browser)"),
    Biz("ebook", "Ebook banana + bechna", "AI se ebook likhna (ya printable planner banana), PDF + cover banana, apni website par bechna; paise aate hi download link.", "/ebook", "AI model + payment API (UPI / Razorpay)"),
]
BY_KEY = {b.key: b for b in BUSINESSES}


@dataclass(frozen=True)
class Site:
    """A website that bundles two businesses together, so a customer sees one coherent site instead of two half-finished ones."""
    key: str
    label: str
    blurb: str
    members: tuple[str, ...]


SITES = [
    Site("shop", "Shop website", "Dropshipping + Print-on-demand, ek hi cart/checkout mein - dono ka purchase flow same hai.", ("dropship", "pod")),
    Site("content", "Content website", "Affiliate + Ebook, ek hi content/blog-traffic site par - affiliate 'Buy at' link hai, ebook apna buy-now + download hai.", ("affiliate", "ebook")),
]
SITE_BY_KEY = {s.key: s for s in SITES}
SITE_MEMBERS = {s.key: s.members for s in SITES}


def pod_connection_ids(db: Session) -> list[int]:
    return [c.id for c in db.query(Connection).filter(Connection.type.like("pod\\_%", escape="\\")).all()]


def product_kinds(db: Session, biz: str):
    """SQL condition: products that belong to this business (affiliate by kind, pod = from a POD supplier connection, dropship = the rest)."""
    pod_ids = pod_connection_ids(db) or [-1]
    if biz == "affiliate":
        return Product.kind == "affiliate"
    if biz == "pod":
        return (Product.kind != "affiliate") & Product.supplier_connection_id.in_(pod_ids)
    return (Product.kind != "affiliate") & or_(Product.supplier_connection_id.is_(None), Product.supplier_connection_id.notin_(pod_ids))


def _site_biz_keys(biz: str) -> set[str]:
    """Which of the 3 product-table businesses (affiliate/pod/dropship) a `biz` filter value is allowed to show.
    '' = every business; a plain business key = just itself; a site key (shop/content) = its members that are product-table businesses (ebook has no Products row, so 'content' only ever matches affiliate here)."""
    if not biz:
        return {"affiliate", "pod", "dropship"}
    if biz in SITE_MEMBERS:
        return {m for m in SITE_MEMBERS[biz] if m in ("affiliate", "pod", "dropship")}
    return {biz}


def filter_products(db: Session, q, biz: str = ""):
    """Keep only products of businesses that are ON; `biz` narrows to one business or one merged site (shop/content)."""
    allowed = _site_biz_keys(biz)
    keys = [b for b in ("affiliate", "pod", "dropship") if MODE.is_on(db, b) and b in allowed]
    if not keys:
        return q.filter(Product.id < 0)
    return q.filter(or_(*[product_kinds(db, k) for k in keys]))


def site_of(db: Session, key: str) -> str:
    return S.get(db, f"biz_{key}_site", "").strip()


def set_site(db: Session, key: str, url: str) -> Optional[str]:
    url = url.strip().rstrip("/")
    if url and not url.lower().startswith(("http://", "https://")):
        return "Website URL http:// ya https:// se shuru hona chahiye."
    S.set_value(db, f"biz_{key}_site", url)
    return None


def status(db: Session) -> list[dict]:
    now = utcnow()
    out = []
    for b in BUSINESSES:
        row = {"key": b.key, "label": b.label, "blurb": b.blurb, "page": b.page, "api": b.api, "built": b.built, "on": MODE.is_on(db, b.key), "stats": []}
        if b.key == "affiliate":
            from . import earnings as EA
            c = EA.click_stats(db)
            row["stats"] = [("Live products", db.query(Product).filter(Product.kind == "affiliate", Product.listing_status == "listed").count()),
                            ("Clicks (hafta)", c["week"]), ("Kamai 30 din", f"{EA.totals(db, 30)['total']:.2f} USD")]
        elif b.key == "pod":
            row["stats"] = [("Designs", db.query(Design).count()),
                            ("Live products", db.query(Product).filter(product_kinds(db, "pod"), Product.listing_status == "listed").count()),
                            ("Orders (30 din)", db.query(OrderItem.order_id).join(Order, Order.id == OrderItem.order_id).join(Product, Product.id == OrderItem.product_id)
                             .filter(product_kinds(db, "pod"), Order.created_at >= now - timedelta(days=30)).distinct().count())]
        elif b.key == "dropship":
            row["stats"] = [("Live products", db.query(Product).filter(product_kinds(db, "dropship"), Product.listing_status == "listed").count()),
                            ("Browser tasks", db.query(BrowserTask).count()), ("Insaan ka intezar", db.query(BrowserTask).filter(BrowserTask.status == "needs_human").count())]
        elif b.key == "ebook":
            from . import ebook_shop as ES
            row["stats"] = [("Ebooks", db.query(Ebook).count()), ("Live", db.query(Ebook).filter(Ebook.status == "listed").count()),
                            ("Bikri", db.query(EbookOrder).filter(EbookOrder.status == "paid").count()), ("Kamai 30 din", f"{ES.revenue(db, 30):.2f} USD")]
        out.append(row)
    return out


def site_status(db: Session) -> list[dict]:
    """The 2 merged websites (shop/content), each with its own deploy/domain state, for the Business page."""
    return [{"key": s.key, "label": s.label, "blurb": s.blurb, "members": [BY_KEY[m].label for m in s.members if m in BY_KEY],
             "site": site_of(db, s.key), "project": default_project(db, s.key), "deploy": S.get(db, f"biz_{s.key}_deploy", ""),
             "domain": S.get(db, f"biz_{s.key}_domain", ""), "domain_state": S.get(db, f"biz_{s.key}_domain_state", "")} for s in SITES]


def start_selected(db: Session, keys: list[str]) -> list[str]:
    return [k for k in keys if MODE.set_on(db, k, True)]


def stop_selected(db: Session, keys: list[str]) -> list[str]:
    return [k for k in keys if MODE.set_on(db, k, False)]


# ---- a merged website per site group (own Vercel project) -------------------------------------------------
def default_project(db: Session, key: str) -> str:
    return S.get(db, f"biz_{key}_project", "").strip() or f"cheaperdeals-{key}"


def deploy_site(db: Session, key: str, project: str = "") -> dict:
    """Deploy this site's website to its own Vercel project (through the Vercel CLI you are logged in to). Records the result; never raises."""
    from . import hostcli
    if key not in SITE_BY_KEY:
        return {"ok": False, "msg": "Galat website."}
    project = (project or default_project(db, key)).strip().lower()
    backend = S.get(db, "host_backend_url", "").strip()
    try:
        r = hostcli.vercel_deploy(db, project, backend, biz=key)
    except Exception as e:  # CliError or anything the CLI threw: the page shows it
        msg = str(e)[:300]
        S.set_value(db, f"biz_{key}_deploy", f"fail {utcnow():%Y-%m-%d %H:%M}: {msg}")
        return {"ok": False, "msg": msg}
    S.set_value(db, f"biz_{key}_project", project)
    set_site(db, key, r["site"])
    S.set_value(db, f"biz_{key}_deploy", f"ok {utcnow():%Y-%m-%d %H:%M}: {r['site']}")
    return {"ok": True, "site": r["site"], "msg": r["site"]}


_DOMAIN = __import__("re").compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


def clean_domain(raw: str) -> str:
    """'shop.example.com' from anything the owner pasted; ValueError(text) when it is not a plain domain."""
    d = (raw or "").strip().lower()
    d = d.split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0].strip(".")
    if not d:
        return ""
    if not _DOMAIN.match(d) or d.endswith(".vercel.app"):
        raise ValueError("Ye domain sahi nahi lagta (jaise shop.example.com ya example.com). vercel.app wala address alag se mil hi jaata hai.")
    return d


def dns_help(domain: str) -> list[str]:
    root = domain.count(".") == 1
    return ([f"{domain}  →  A record  →  76.76.21.21", f"www.{domain}  →  CNAME  →  cname.vercel-dns.com"] if root
            else [f"{domain}  →  CNAME  →  cname.vercel-dns.com"]) + ["DNS badalne ke baad 10 minute se kuch ghante lag sakte hain; Vercel ka certificate (https) khud ban jaata hai."]


def attach_domain(db: Session, key: str, raw: str) -> dict:
    """Saves the domain for a site and (when it has a Vercel project) attaches it through the Vercel CLI. Never raises. A domain is only ever added to the site's
    own project; nothing is bought here."""
    from . import hostcli
    if key not in SITE_BY_KEY:
        return {"ok": False, "msg": "Galat website."}
    try:
        d = clean_domain(raw)
    except ValueError as e:
        return {"ok": False, "msg": str(e)}
    if not d:
        S.set_value(db, f"biz_{key}_domain", "")
        return {"ok": True, "msg": "Domain hata diya (Vercel se bhi hatana ho to Vercel dashboard mein karo).", "dns": []}
    project = S.get(db, f"biz_{key}_project", "").strip()
    S.set_value(db, f"biz_{key}_domain", d)
    if not project:
        return {"ok": True, "msg": "Domain save ho gaya. Pehle is website ko Deploy karo, phir domain attach hoga.", "dns": dns_help(d), "attached": False}
    try:
        out = hostcli.vercel_domain_add(db, d, project)
    except Exception as e:
        return {"ok": False, "msg": str(e)[:300], "dns": dns_help(d), "attached": False}
    S.set_value(db, f"biz_{key}_domain_state", f"attached {utcnow():%Y-%m-%d %H:%M}")
    set_site(db, key, "https://" + d)
    return {"ok": True, "msg": "Vercel ne domain project se jod diya: " + out[-160:].strip(), "dns": dns_help(d), "attached": True}


def deploy_async(database, key: str, project: str = "") -> None:
    """Runs deploy_site in its own thread and session (a deploy takes minutes)."""
    import threading

    def go():
        with database.SessionLocal() as s:
            try:
                deploy_site(s, key, project)
                s.commit()
            except Exception:
                s.rollback()
    threading.Thread(target=go, name=f"deploy-{key}", daemon=True).start()


def site_keys_for_businesses(biz_keys: list[str]) -> list[str]:
    """The merged-site keys (shop/content) whose members overlap `biz_keys` (business keys, e.g. just-started businesses)."""
    want = set(biz_keys)
    return [s.key for s in SITES if want & set(s.members)]


def deploy_due(db: Session, keys: list[str]) -> list[str]:
    """Given businesses just started (`keys`), the merged sites touching them that already have their own Vercel project saved: Start refreshes those sites too."""
    return [k for k in site_keys_for_businesses(keys) if S.get(db, f"biz_{k}_project", "").strip()]
