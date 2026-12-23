"""Framework sections (v24.67): for each business (Affiliate, Dropship, POD, Ebook) its own agents, its live workflow and its management links, in one place.
The numbers are plain counts from our own tables; the agent cards come from the same snapshot the Agents page uses, filtered to this framework."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import (CONFIRMED, FAILED_MANUAL, FAILED_RETRY, SHIPPED, DELIVERED, SUBMITTED, AdDraft, Click, Connection, Design, Earning, Ebook, EbookOrder, Order, OrderItem,
                      PodItem, Post, Product, VideoScript)
from . import agents as A
from . import mode as MODE

SUPPLIER_POD = ("pod_printful", "pod_printify")


def _prod(db, **kw):
    return db.query(Product).filter_by(**kw)


def _steps_affiliate(db):
    since = utcnow() - timedelta(days=7)
    return [("Programs jude", db.query(Connection).filter(Connection.kind == "affiliate", Connection.enabled.is_(True)).count(), "affiliate"),
            ("Products listed", _prod(db, kind="affiliate", listing_status="listed").count(), "affiliate"),
            ("Clicks (7 din)", db.query(Click).filter(Click.created_at >= since).count(), "traffic"),
            ("Kamai ki entries", db.query(Earning).count(), "affiliate"),
            ("Content (blog/video/ads)", db.query(Post).count() + db.query(VideoScript).count() + db.query(AdDraft).count(), "traffic")]


def _steps_dropship(db):
    ok = db.query(Order)
    return [("Supplier jude", db.query(Connection).filter(Connection.kind == "supplier", Connection.enabled.is_(True), Connection.type.notin_(SUPPLIER_POD)).count(), "catalog"),
            ("Products listed", _prod(db, kind="dropship", listing_status="listed").count(), "catalog"),
            ("Orders aaye", ok.count(), "router"),
            ("Supplier ko gaye", ok.filter(Order.status.in_((SUBMITTED, CONFIRMED))).count(), "router"),
            ("Shipped / delivered", ok.filter(Order.status.in_((SHIPPED, DELIVERED))).count(), "tracking"),
            ("Aapki zaroorat (fail)", ok.filter(Order.status.in_((FAILED_MANUAL, FAILED_RETRY))).count(), "router")]


def _steps_pod(db):
    day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return [("Designs (aaj)", f"{db.query(Design).filter(Design.created_at >= day).count()} / {db.query(Design).count()} kul", "pod"),
            ("Supplier par bane", db.query(PodItem).filter(PodItem.status.in_(("created", "listed"))).count(), "pod"),
            ("Shop par listed", _prod(db, kind="pod", listing_status="listed").count(), "pod"),
            ("Orders (POD items)", db.query(OrderItem).join(Product, Product.id == OrderItem.product_id).filter(Product.kind == "pod").count(), "router"),
            ("Dikkat wale items", db.query(PodItem).filter(PodItem.status == "error").count(), "podcare")]


def _steps_ebook(db):
    return [("Ebooks (kul)", db.query(Ebook).count(), "ebook"), ("Listed", db.query(Ebook).filter(Ebook.status == "listed").count(), "ebook"),
            ("Draft (tumhare review ke liye)", db.query(Ebook).filter(Ebook.status == "draft").count(), "ebook"),
            ("Paid orders", db.query(EbookOrder).filter(EbookOrder.status == "paid").count(), "ebook")]


FRAMEWORKS = {
    "affiliate": {"title": "Affiliate framework", "agents": ("affiliate", "traffic", "video", "ads"), "jobs": ("affiliate_run", "earnings_run", "traffic_run", "video_run", "ads_run"), "steps": _steps_affiliate,
                  "flow": "Program/feed jodo → products website par → visitor click → network ki kamai (API) → Money",
                  "manage": (("Programs (30)", "/programs"), ("Products", "/products"), ("Earnings", "/earnings"), ("Traffic", "/traffic"), ("Video scripts", "/video"), ("Ads draft", "/ads"), ("Website", "/website"))},
    "dropship": {"title": "Dropship framework", "agents": ("catalog", "browser", "router", "tracking", "stock", "playbook", "strategist", "scout", "reconciler", "support"),
                 "jobs": ("catalog_run", "browser_run", "process_pending", "tracking_sync", "stock_price_sync", "playbook_run", "strategy_run", "price_watch", "reconcile", "support_run"), "steps": _steps_dropship,
                 "flow": "Supplier (CJ) → import → website → order → risk/margin check → supplier ko order → tracking → delivery → Money",
                 "manage": (("Import", "/catalog"), ("Products", "/products"), ("Orders", "/orders"), ("Approvals", "/approvals"), ("Risk", "/risk"), ("Returns", "/returns"), ("Playbook", "/playbook"), ("Strategy", "/strategy"), ("Browser agent", "/browser"), ("Support", "/support"))},
    "pod": {"title": "Print-on-demand framework", "agents": ("pod", "podstudio", "podfinder", "podreviewer", "podautopilot", "podmgr", "podcare", "siteauditor", "siteguard", "storeagents"), "jobs": ("pod_run", "pod_manager_run", "pod_care_run", "site_watch_run", "store_agents_run"), "steps": _steps_pod,
            "flow": "Niche → AI designer team (look chunna) → design → Quality Checker → Printful/Printify par product → shop par listing → order → supplier print+ship → Money",
            "manage": (("Designs", "/pod/designs"), ("Listings", "/pod/listings"), ("Settings", "/pod/settings"), ("Designer AI", "/pod/studio"), ("Design Finder", "/pod/finder"), ("Care", "/pod/care"), ("Manager", "/podmanager"), ("Store Manager AI", "/storeagent"), ("Connections", "/connect"))},
    "ebook": {"title": "Ebook framework", "agents": ("ebook", "traffic"), "jobs": ("ebook_run", "traffic_run"), "steps": _steps_ebook,
              "flow": "Ebook likhna (AI ya planner) → PDF + cover → draft → tumhara review → listed → checkout → download → Money",
              "manage": (("Ebooks", "/ebook"), ("Traffic", "/traffic"), ("Website", "/website"))},
}


def view(db: Session, key: str) -> dict:
    fw = FRAMEWORKS[key]
    snap = A.snapshot(db)
    cards = [c for c in snap["cards"] if c["key"] in fw["agents"]]
    names = {c["key"]: c["name"] for c in cards}
    feed = [e for e in snap["feed"] if e.agent in fw["agents"]][:20]
    busy = {c["key"] for c in cards if c["state"] == "working"}
    steps = [{"label": lab, "n": n, "agent": ag, "busy": ag in busy} for lab, n, ag in fw["steps"](db)]
    return {"key": key, "fw": fw, "on": MODE.is_on(db, key), "cards": cards, "names": names, "feed": feed, "steps": steps, "working": len(busy),
            "errors": sum(c["state"] in ("error", "stuck") for c in cards)}
