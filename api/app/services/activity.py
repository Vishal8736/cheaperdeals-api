"""Activity journal (v24.39): one organised, plain-text account of what EVERY framework has done - orders, listings, designs, ebooks, clicks,
earnings, support, marketing and every agent run - written so a person, or any AI that is handed the text, understands the whole business at once.

Three ways it reaches the person:
  * report()         the full text (Diagnostics > "Kaam ka hisaab", the download, the MCP tool, and inside the diagnostics report),
  * log_digest()     one line per framework written to the log every hour (and after Start), so the log file itself tells the story,
  * mirror_event()   every agent action (the live feed) is also written to the log as it happens.

Everything is read from this database only (counts from the real tables, never invented). A block that cannot be read says so instead of
breaking the report. No secrets are ever included (counts, names of businesses, short agent messages; the caller redacts the final text)."""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import utcnow
from ..version import VERSION

log = logging.getLogger("cheapedeal.activity")

FRAMEWORKS = ("dropship", "pod", "ebook", "affiliate", "marketing", "support")
# which agents belong to which framework (as named in job_runner.JOB_AGENT)
AGENTS_OF = {
    "dropship": ("catalog", "router", "sweeper", "tracking", "stock", "reconciler", "strategist", "playbook", "scout", "browser"),
    "pod": ("pod",),
    "ebook": ("ebook",),
    "affiliate": ("affiliate",),
    "marketing": ("traffic", "video", "ads"),
    "support": ("support",),
}


def _n(q) -> int:
    try:
        return int(q.scalar() or 0)
    except Exception:
        return 0


def _by(db: Session, col, *filters) -> dict:
    try:
        q = db.query(col, func.count()).group_by(col)
        for f in filters:
            q = q.filter(f)
        return {str(k): int(v) for k, v in q.all()}
    except Exception:
        return {}


def _fmt(d: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted(d.items())) or "koi nahi"


def _usd(v) -> str:
    try:
        return f"${Decimal(v or 0):.2f}"
    except Exception:
        return "$0.00"


def _events(db: Session, agents, since, limit: int) -> list:
    from ..models import AgentEvent
    try:
        return db.query(AgentEvent).filter(AgentEvent.agent.in_(list(agents)), AgentEvent.created_at >= since).order_by(AgentEvent.id.desc()).limit(limit).all()
    except Exception:
        return []


def _lines(evs) -> list[str]:
    return [f"    {e.created_at:%d %b %H:%M} [{e.level}] {e.agent}: {e.message[:220]}" for e in evs] or ["    (is samay mein koi action nahi)"]


# ---- the numbers, one function per framework -------------------------------------------------------------------------------
def counts(db: Session, hours: int = 24) -> dict:
    """The raw numbers (also what log_digest() writes and what tests check). Total = ever; window = last `hours`."""
    from .. import models as M
    since = utcnow() - timedelta(hours=hours)
    out: dict = {"window_hours": hours}

    def block(name, fn):
        try:
            out[name] = fn()
        except Exception as e:  # one unreadable table never breaks the rest
            out[name] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}

    def dropship():
        P = M.Product  # v24.64: only real dropship products (POD variants were being counted here and made the report look like 187 dropship products)
        K = P.kind == "dropship"
        return {"products_total": _n(db.query(func.count(P.id)).filter(K)),
                "products_listed": _n(db.query(func.count(P.id)).filter(K, P.listing_status == "listed")),
                "products_draft": _n(db.query(func.count(P.id)).filter(K, P.listing_status == "draft")),
                "products_new_window": _n(db.query(func.count(P.id)).filter(K, P.created_at >= since)) if hasattr(P, "created_at") else 0,
                "store_listings": _n(db.query(func.count(M.ProductListing.id)).filter(M.ProductListing.status == "listed")),
                "listing_errors": _n(db.query(func.count(M.ProductListing.id)).filter(M.ProductListing.status == "error")),
                "orders_total": _n(db.query(func.count(M.Order.id))),
                "orders_window": _n(db.query(func.count(M.Order.id)).filter(M.Order.created_at >= since)),
                "orders_by_status": _by(db, M.Order.status),
                "shop_orders_paid": _n(db.query(func.count(M.ShopOrder.id)).filter(M.ShopOrder.status == "paid")),
                "shop_orders_pending": _n(db.query(func.count(M.ShopOrder.id)).filter(M.ShopOrder.status == "pending")),
                "supplier_orders": _by(db, M.SupplierOrder.state),
                "open_alerts": _n(db.query(func.count(M.Alert.id)).filter(M.Alert.resolved.is_(False)))}

    def pod():
        D, I = M.Design, M.PodItem
        errs = db.query(I.title, I.error).filter(I.status == "error").order_by(I.id.desc()).limit(3).all()
        return {"designs_total": _n(db.query(func.count(D.id))),
                "designs_window": _n(db.query(func.count(D.id)).filter(D.created_at >= since)),
                "designs_by_source": _by(db, D.source),
                "items_by_status": _by(db, I.status),
                "items_listed_window": _n(db.query(func.count(I.id)).filter(I.status == "listed", I.created_at >= since)),
                "products_by_type": _by(db, I.ptype, I.status.in_(("created", "listed"))),
                "pod_connections": [f"{n} ({t})" for n, t in db.query(M.Connection.name, M.Connection.type).filter(M.Connection.type.in_(("pod_printful", "pod_printify")), M.Connection.enabled.is_(True)).all()],
                "recent_errors": [f"{(t or '?')[:60]}: {(e or '')[:120]}" for t, e in errs]}

    def ebook():
        E, O = M.Ebook, M.EbookOrder
        paid = db.query(func.count(O.id), func.coalesce(func.sum(O.total_usd), 0)).filter(O.status == "paid").one()
        return {"ebooks_total": _n(db.query(func.count(E.id))),
                "ebooks_window": _n(db.query(func.count(E.id)).filter(E.created_at >= since)),
                "ebooks_by_status": _by(db, E.status), "ebooks_by_source": _by(db, E.source),
                "pages_total": _n(db.query(func.coalesce(func.sum(E.pages), 0))),
                "orders_by_status": _by(db, O.status), "paid_orders": int(paid[0] or 0), "paid_revenue_usd": _usd(paid[1]),
                "downloads": _n(db.query(func.coalesce(func.sum(O.downloads), 0)))}

    def affiliate():
        C_, E = M.Click, M.Earning
        earn = db.query(E.status, func.count(), func.coalesce(func.sum(E.amount_usd), 0)).group_by(E.status).all()
        return {"programs": _n(db.query(func.count(M.Connection.id)).filter(M.Connection.kind == "affiliate", M.Connection.enabled.is_(True))),
                "clicks_total": _n(db.query(func.count(C_.id))), "clicks_window": _n(db.query(func.count(C_.id)).filter(C_.created_at >= since)),
                "earnings": {str(s): {"count": int(c), "usd": _usd(u)} for s, c, u in earn}}

    def marketing():
        return {"blog_posts": _by(db, M.Post.status), "social_posts": _by(db, M.SocialPost.status), "video_scripts": _by(db, M.VideoScript.status),
                "ad_drafts": _by(db, M.AdDraft.status), "page_hits_window": _n(db.query(func.coalesce(func.sum(M.PageHit.count), 0)).filter(M.PageHit.day >= f"{since:%Y-%m-%d}"))}

    def support():
        return {"tickets": _by(db, M.Ticket.status), "returns": _by(db, M.ReturnCase.status) if hasattr(M.ReturnCase, "status") else {},
                "reviews": _n(db.query(func.count(M.Review.id)))}

    def agents():
        rows = db.query(M.AgentRun.agent, M.AgentRun.status, func.count(), func.coalesce(func.sum(M.AgentRun.processed), 0)).filter(M.AgentRun.started_at >= since).group_by(M.AgentRun.agent, M.AgentRun.status).all()
        res: dict = {}
        for a, st, c, p in rows:
            r = res.setdefault(a, {"runs": 0, "ok": 0, "error": 0, "processed": 0})
            r["runs"] += int(c)
            r["processed"] += int(p)
            if st in ("ok", "error"):
                r[st] += int(c)
        for a in res:
            last = db.query(M.AgentRun).filter(M.AgentRun.agent == a).order_by(M.AgentRun.id.desc()).first()
            res[a]["last_at"] = f"{last.started_at:%d %b %H:%M}" if last else ""
            res[a]["last"] = (last.summary or last.error or "")[:200] if last else ""
        return res

    for name, fn in (("dropship", dropship), ("pod", pod), ("ebook", ebook), ("affiliate", affiliate), ("marketing", marketing), ("support", support), ("agents", agents)):
        block(name, fn)
    return out


def _server(db: Session) -> dict:
    from . import mode as MODE
    from . import settings_service as S
    info = {"version": VERSION, "businesses_on": [k for k in MODE.KEYS if MODE.is_on(db, k)]}
    try:
        from . import engine
        info["engine_running"] = bool(engine.running(db))
    except Exception:
        info["engine_running"] = None
    try:
        info["mode"] = "REHEARSAL (dry-run, asli order nahi jate)" if S.get_bool(db, "dry_run") else "LIVE (asli orders supplier ko jate hain)"
    except Exception:
        info["mode"] = "?"
    return info


def attention(c: dict, on=None) -> list[str]:
    """Plain-language 'look here' flags, derived only from the numbers above."""
    out: list[str] = []
    d, p, e, a = c.get("dropship", {}), c.get("pod", {}), c.get("ebook", {}), c.get("agents", {})
    if d.get("products_total") == 0 and d.get("orders_total") == 0:
        pass
    if d.get("listing_errors"):
        out.append(f"Dropship: {d['listing_errors']} product website par lagne me fail hue.")
    if d.get("open_alerts"):
        out.append(f"{d['open_alerts']} alert abhi khule hain (Alerts page).")
    if p and "error" not in p:
        if on is not None and "pod" not in on:
            out.append("POD business BAND hai, isliye design nahi ban raha (AI ki zaroorat nahi). Businesses page par POD ON karo; Start par Render par bhi chalu ho jata hai.")
        elif p.get("designs_total", 0) == 0:
            out.append("POD: abhi tak ek bhi design nahi bana (chalu hai; POD page par product type aur Printful/Printify connection check karo).")
        elif p.get("designs_window", 0) and not p.get("items_listed_window"):
            out.append("POD: design bane par koi product list nahi hua (Printful/Printify connection ya store check karo).")
        if p.get("items_by_status", {}).get("error"):
            out.append(f"POD: {p['items_by_status']['error']} item error me hain: " + "; ".join(p.get("recent_errors", [])[:2]))
    if e and "error" not in e and e.get("ebooks_total", 0) == 0 and (on is None or "ebook" in on):  # v24.55: a business that is switched off on purpose is not a problem to nag about
        out.append("Ebook: chalu hai par abhi tak koi ebook nahi bani.")
    if d.get("products_total") == 0 and on is not None and not ({"dropship", "affiliate"} & set(on)):
        out.append("Koi product business ON nahi: ads/video agents ke paas banane ko kuch nahi.")
    elif d.get("products_total") == 0:
        out.append("Abhi 0 products: ads/video agents isiliye 'koi naya draft nahi' likhte hain. Import products se products daalo.")
    bad = [f"{k} ({v['error']} fail)" for k, v in a.items() if isinstance(v, dict) and v.get("error")]
    if bad:
        out.append("Agents jo fail hue: " + ", ".join(bad))
    return out


def report(db: Session, hours: int = 24, events: int = 40) -> str:
    """The organised text. Safe to hand to an AI: it starts with how to read it, then one block per framework."""
    now = utcnow()
    since = now - timedelta(hours=hours)
    c = counts(db, hours)
    srv = _server(db)
    L = [f"===== KAAM KA HISAAB / ACTIVITY JOURNAL  {now:%Y-%m-%d %H:%M} UTC  (pichhle {hours} ghante) =====",
         "PADHNE KA TARIKA: 'total' = shuru se ab tak, 'window' = upar likhe ghanton me. Ginti asli database tables se hai, andaza nahi.",
         "Ye ek hi database ka hisaab hai (is copy ka). Render server ka apna alag database hota hai; uska hisaab 'RENDER SERVER' block me alag aata hai.",
         "", "--- SERVER / MODE ---",
         f"Version v{srv['version']} | Chalu businesses: {', '.join(srv['businesses_on']) or 'koi nahi'} | Engine chal raha: {srv['engine_running']} | {srv['mode']}", ""]

    def head(title):
        L.extend([f"--- {title} ---"])

    d = c["dropship"]
    head("DROPSHIP (CJ se products, orders, supplier ko bhejna)")
    if "error" in d:
        L.append(f"  padh nahi paya: {d['error']}")
    else:
        L += [f"  Products: total {d['products_total']} | website par listed {d['products_listed']} | draft {d['products_draft']} | window me naye {d['products_new_window']}",
              f"  Store listings: {d['store_listings']} lage, {d['listing_errors']} fail",
              f"  Orders: total {d['orders_total']} | window me {d['orders_window']} | status: {_fmt(d['orders_by_status'])}",
              f"  Website orders (paid/pending): {d['shop_orders_paid']}/{d['shop_orders_pending']} | Supplier ko gaye: {_fmt(d['supplier_orders'])} | Khule alerts: {d['open_alerts']}",
              "  Aakhri actions:"] + _lines(_events(db, AGENTS_OF["dropship"], since, 8))
    L.append("")

    p = c["pod"]
    head("POD (design banana -> Printful/Printify par product list karna)")
    if "error" in p:
        L.append(f"  padh nahi paya: {p['error']}")
    else:
        L += [f"  Designs bane: total {p['designs_total']} | window me {p['designs_window']} | source: {_fmt(p['designs_by_source'])}",
              f"  POD items (design x product): {_fmt(p['items_by_status'])} | window me list hue {p['items_listed_window']}",
              f"  Product type ke hisaab se (created/listed): {_fmt(p['products_by_type'])}",
              f"  Jude POD connections: {', '.join(p['pod_connections']) or 'koi nahi'}"]
        if p["recent_errors"]:
            L.append("  Aakhri errors: " + " | ".join(p["recent_errors"]))
        L.append("  Aakhri actions:")
        L += _lines(_events(db, AGENTS_OF["pod"], since, 8))
    L.append("")

    e = c["ebook"]
    head("EBOOK (ebook banana, bechna, download)")
    if "error" in e:
        L.append(f"  padh nahi paya: {e['error']}")
    else:
        L += [f"  Ebooks bani: total {e['ebooks_total']} | window me {e['ebooks_window']} | status: {_fmt(e['ebooks_by_status'])} | source: {_fmt(e['ebooks_by_source'])} | kul pages {e['pages_total']}",
              f"  Orders: {_fmt(e['orders_by_status'])} | paid {e['paid_orders']} (kamai {e['paid_revenue_usd']}) | downloads {e['downloads']}",
              "  Aakhri actions:"] + _lines(_events(db, AGENTS_OF["ebook"], since, 6))
    L.append("")

    a = c["affiliate"]
    head("AFFILIATE (programs, clicks, network kamai)")
    if "error" in a:
        L.append(f"  padh nahi paya: {a['error']}")
    else:
        earn = ", ".join(f"{s}: {v['count']} ({v['usd']})" for s, v in a["earnings"].items()) or "koi nahi"
        L += [f"  Jude programs: {a['programs']} | Clicks: total {a['clicks_total']}, window me {a['clicks_window']} | Network kamai (asli, network ne bataya): {earn}",
              "  Aakhri actions:"] + _lines(_events(db, AGENTS_OF["affiliate"], since, 6))
    L.append("")

    m = c["marketing"]
    head("MARKETING (blog, social, video script, ads)")
    if "error" in m:
        L.append(f"  padh nahi paya: {m['error']}")
    else:
        L += [f"  Blog posts: {_fmt(m['blog_posts'])} | Social posts: {_fmt(m['social_posts'])} | Video scripts: {_fmt(m['video_scripts'])} | Ad drafts: {_fmt(m['ad_drafts'])} | Page hits (window): {m['page_hits_window']}",
              "  Aakhri actions:"] + _lines(_events(db, AGENTS_OF["marketing"], since, 6))
    L.append("")

    s = c["support"]
    head("SUPPORT (tickets, returns, reviews)")
    if "error" in s:
        L.append(f"  padh nahi paya: {s['error']}")
    else:
        L += [f"  Tickets: {_fmt(s['tickets'])} | Returns: {_fmt(s['returns'])} | Reviews: {s['reviews']}"] + _lines(_events(db, AGENTS_OF["support"], since, 4))
    L.append("")

    head("AGENTS (har agent ne window me kitni baar kaam kiya)")
    ag = c["agents"]
    if "error" in ag:
        L.append(f"  padh nahi paya: {ag['error']}")
    elif not ag:
        L.append("  is samay me kisi agent ne kaam nahi kiya (kuch agents tabhi likhte hain jab unhe kaam mile).")
    else:
        for name in sorted(ag):
            r = ag[name]
            L.append(f"  {name:<11} runs {r['runs']:<3} ok {r['ok']:<3} error {r['error']:<3} processed {r['processed']:<4} aakhri {r['last_at']}: {r['last']}")
    L.append("")

    head("DHYAN DENE WALI BAATEN")
    flags = attention(c, srv.get("businesses_on"))
    L += [f"  - {f}" for f in flags] or ["  koi nahi: upar ke numbers me abhi koi saaf dikkat nahi dikhti."]
    L.append("")

    head("KHULE ALERTS (kya hain, kab se)")
    try:
        from .. import models as M
        al = db.query(M.Alert).filter(M.Alert.resolved.is_(False)).order_by(M.Alert.id.desc()).limit(10).all()
        L += [f"  {a.created_at:%d %b %H:%M} [{a.level}] {a.source}: {(a.message or '')[:220]}" for a in al] or ["  koi nahi"]
    except Exception as ex:
        L.append(f"  (alerts nahi padh paya: {type(ex).__name__})")
    L.append("")

    head(f"SAB AGENTS KE AAKHRI {events} ACTIONS (naya pehle)")
    from ..models import AgentEvent
    try:
        evs = db.query(AgentEvent).order_by(AgentEvent.id.desc()).limit(events).all()
    except Exception:
        evs = []
    L += _lines(evs)
    return "\n".join(L)


# ---- the log ---------------------------------------------------------------------------------------------------------------
def log_digest(db: Session, hours: int = 24) -> list[str]:
    """One INFO line per framework into the log (file + Diagnostics). Returns the lines (tests)."""
    c = counts(db, hours)
    lines = []

    def put(name, text):
        lines.append(f"ACTIVITY {name}: {text}")
        log.info(f"ACTIVITY {name}: {text}", extra={"cat": "activity"})

    d, p, e, a, m, s = (c.get(k, {}) for k in ("dropship", "pod", "ebook", "affiliate", "marketing", "support"))
    if "error" not in d:
        put("dropship", f"products {d['products_total']} (listed {d['products_listed']}), orders {d['orders_total']} (window {d['orders_window']}), status {_fmt(d['orders_by_status'])}")
    if "error" not in p:
        put("pod", f"designs {p['designs_total']} (window {p['designs_window']}), items {_fmt(p['items_by_status'])}, listed in window {p['items_listed_window']}")
    if "error" not in e:
        put("ebook", f"ebooks {e['ebooks_total']} (window {e['ebooks_window']}), orders {_fmt(e['orders_by_status'])}, paid {e['paid_orders']} ({e['paid_revenue_usd']})")
    if "error" not in a:
        earn_txt = ", ".join(k + ":" + str(v["count"]) for k, v in a["earnings"].items()) or "none"
        put("affiliate", f"programs {a['programs']}, clicks {a['clicks_total']} (window {a['clicks_window']}), earnings {earn_txt}")
    if "error" not in m:
        put("marketing", f"blog {_fmt(m['blog_posts'])}, social {_fmt(m['social_posts'])}, video {_fmt(m['video_scripts'])}, ads {_fmt(m['ad_drafts'])}")
    if "error" not in s:
        put("support", f"tickets {_fmt(s['tickets'])}, returns {_fmt(s['returns'])}")
    ag = c.get("agents", {})
    if isinstance(ag, dict) and "error" not in ag:
        put("agents", "; ".join(f"{k} runs={v['runs']} err={v['error']} done={v['processed']}" for k, v in sorted(ag.items())) or "no runs in window")
    try:
        on = _server(db).get("businesses_on")
    except Exception:
        on = None
    for f in attention(c, on):
        log.warning(f"ACTIVITY attention: {f}", extra={"cat": "activity"})
    return lines


def mirror_event(agent: str, level: str, message: str, order_id=None) -> None:
    """Every agent action also lands in the log, as it happens (called by agents.event)."""
    lv = {"ok": logging.INFO, "info": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}.get(level, logging.INFO)
    suffix = f" (order #{order_id})" if order_id else ""
    log.log(lv, f"[{agent}] {message[:400]}{suffix}", extra={"cat": "activity"})
