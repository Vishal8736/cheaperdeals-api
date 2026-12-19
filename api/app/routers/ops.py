"""System page, backups, read-only API, search, CSV export, bulk product actions, customer tracking page, PWA manifest."""
from __future__ import annotations

import csv
import io
from decimal import Decimal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..adapters.base import StoreError
from ..models import Order, Product, StrategyRec
from ..security import require_login, verify_csrf
from ..services import ops as OPS
from ..services import settings_service as S
from ..services import sync as Y
from ..services.pricing import sell_price
from .deps import get_db, get_rt
from .ui import back, flash, page

router = APIRouter()
auth = APIRouter(dependencies=[Depends(require_login)])


@auth.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request, db: Session = Depends(get_db)):
    from ..services import wizard
    st = wizard.steps(db, request.app.state.cfg)
    req = [x for x in st if x["required"]]
    return page(request, db, "setup.html", steps=st, done=sum(1 for x in req if x["done"]), total=len(req), next_step=next((x for x in st if x["required"] and not x["done"]), None))


@auth.get("/guide", response_class=HTMLResponse)
def guide_page(request: Request, db: Session = Depends(get_db)):
    return page(request, db, "guide.html", version=OPS.VERSION)


@auth.get("/workflow", response_class=HTMLResponse)
def workflow_page(request: Request, db: Session = Depends(get_db)):
    """v24.23: one page listing how every business/framework actually works, start to finish - a workflow summary,
    not a page-by-page how-to-use (that's /guide)."""
    return page(request, db, "workflow.html", version=OPS.VERSION)


# ---- system --------------------------------------------------------------------------------
@auth.get("/system", response_class=HTMLResponse)
def system_page(request: Request, db: Session = Depends(get_db)):
    sched = getattr(request.app.state, "scheduler", None)
    alive = None if not request.app.state.cfg.internal_scheduler else bool(sched is not None and sched.is_alive())
    cfg = request.app.state.cfg
    return page(request, db, "system.html", checks=OPS.health_checks(db, cfg, alive), version=OPS.VERSION, key=OPS.api_key(db),
                backups=[(p.name, p.stat().st_size // 1024) for p in OPS.list_backups(cfg)], can_backup=OPS.sqlite_path(cfg) is not None,
                restore_pending=OPS.pending_restore(cfg),
                base=str(request.base_url).rstrip("/"), sys={"heartbeat_url": S.get(db, "heartbeat_url", ""), "digest_hour": S.get(db, "digest_hour", "9"),
                "customer_emails": S.get_bool(db, "customer_emails"), "hb_ok": S.get(db, "heartbeat_last_ok", ""), "hb_err": S.get(db, "heartbeat_last_error", "")})


@auth.post("/system/settings", dependencies=[Depends(verify_csrf)])
async def system_settings(request: Request, db: Session = Depends(get_db)):
    form = {k: str(v) for k, v in (await request.form()).items()}
    url = form.get("heartbeat_url", "").strip()
    if url and not url.lower().startswith(("http://", "https://")):
        flash(request, "error", "Heartbeat address must start with http:// or https://")
        return back("/system")
    try:
        hour = int(form.get("digest_hour", "9") or 9)
        if not 0 <= hour <= 23:
            raise ValueError
    except ValueError:
        flash(request, "error", "Report hour must be a number from 0 to 23")
        return back("/system")
    S.set_value(db, "heartbeat_url", url)
    S.set_value(db, "digest_hour", str(hour))
    S.set_value(db, "customer_emails", "true" if form.get("customer_emails") in ("on", "true", "1") else "false")
    db.commit()
    flash(request, "ok", "System settings saved.")
    return back("/system")


@auth.post("/system/backup", dependencies=[Depends(verify_csrf)])
def backup_now(request: Request):
    try:
        p = OPS.backup_now(request.app.state.cfg)
        flash(request, "ok" if p else "warn", f"Backup saved: {p.name}" if p else "Backups here work for SQLite only. Use pg_dump for PostgreSQL.")
    except Exception as e:
        flash(request, "error", f"Backup failed: {e}")
    return back("/system")


@auth.get("/system/backup/{name}")
def backup_download(name: str, request: Request):
    for p in OPS.list_backups(request.app.state.cfg):
        if p.name == name:  # only files we made ourselves: no path from the user is ever opened
            return FileResponse(str(p), filename=p.name, media_type="application/octet-stream")
    raise HTTPException(404, "Backup not found")


@auth.post("/system/restore", dependencies=[Depends(verify_csrf)])
async def restore_stage(request: Request, file: UploadFile = File(...)):
    try:
        data = await file.read()
        OPS.stage_restore(request.app.state.cfg, data)
        flash(request, "ok", "Restore file stage ho gayi. App ko RESTART karo (Ctrl+C karke phir se chalao) - tabhi ye database ban jayegi.")
    except ValueError as e:
        flash(request, "bad", str(e))
    except Exception as e:
        flash(request, "error", f"Restore stage nahi hui: {e}")
    return back("/system")


@auth.post("/system/restore/cancel", dependencies=[Depends(verify_csrf)])
def restore_cancel(request: Request):
    OPS.cancel_restore(request.app.state.cfg)
    flash(request, "ok", "Pending restore cancel ho gayi.")
    return back("/system")


@auth.post("/system/api-key", dependencies=[Depends(verify_csrf)])
def new_api_key(request: Request, db: Session = Depends(get_db)):
    OPS.api_key(db, rotate=True)
    db.commit()
    flash(request, "ok", "New API key created. The old one stopped working.")
    return back("/system")


# ---- read-only API v1 (X-API-Key) ----------------------------------------------------------
def need_key(x_api_key: str = Header(""), db: Session = Depends(get_db)):
    if not OPS.check_api_key(db, x_api_key):
        raise HTTPException(401, "Missing or wrong X-API-Key")


api = APIRouter(prefix="/api/v1", dependencies=[Depends(need_key)])


@api.get("/products")
def api_products(limit: int = 200, db: Session = Depends(get_db)):
    return [{"id": p.id, "title": p.title, "sku": p.sku, "cost_usd": str(p.supplier_price), "price_usd": str(p.selling_price), "stock": p.stock,
             "active": p.active, "hidden": p.auto_hidden, "status": p.listing_status, "strategy_managed": p.strategy_managed}
            for p in db.query(Product).order_by(Product.id).limit(max(1, min(limit, 1000)))]


@api.get("/orders")
def api_orders(limit: int = 100, status: str = "", db: Session = Depends(get_db)):
    q = db.query(Order).order_by(Order.id.desc())
    if status:
        q = q.filter(Order.status == status)
    return [{"id": o.id, "number": o.store_order_number, "status": o.status, "total": str(o.total), "currency": o.currency, "country": o.ship_country_code,
             "created_at": o.created_at.isoformat(), "tracking": (o.tracking[-1].tracking_number if o.tracking else "")} for o in q.limit(max(1, min(limit, 500)))]


@api.get("/opportunities")
def api_opportunities(db: Session = Depends(get_db)):
    from ..models import Market
    names = {m.id: m.code for m in db.query(Market)}
    return [{"product_id": r.product_id, "market": names.get(r.market_id, ""), "status": r.status, "our_price_usd": str(r.price_usd), "market_price_usd": str(r.reference_usd),
             "profit_usd": str(r.profit_usd), "reason": r.reason} for r in db.query(StrategyRec).order_by(StrategyRec.profit_usd.desc())]


@api.get("/stats")
def api_stats(db: Session = Depends(get_db)):
    from ..services import analytics as AN
    r = AN.report(db, None, 30)
    return {"orders_30d": r["orders"], "revenue_30d": str(r["revenue"]), "profit_30d": str(r["profit"]), "margin_pct": str(r["margin"]), "version": OPS.VERSION}


# ---- search --------------------------------------------------------------------------------
@auth.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "", db: Session = Depends(get_db)):
    q = q.strip()[:80]
    prods = orders = []
    if q:
        like = f"%{q}%"
        prods = db.query(Product).filter(or_(Product.title.ilike(like), Product.sku.ilike(like), Product.category.ilike(like))).order_by(Product.id.desc()).limit(25).all()
        orders = db.query(Order).filter(or_(Order.store_order_number.ilike(like), Order.customer_name.ilike(like), Order.customer_email.ilike(like))).order_by(Order.id.desc()).limit(25).all()
    return page(request, db, "search.html", q=q, prods=prods, orders=orders)


# ---- orders CSV ----------------------------------------------------------------------------
@auth.get("/orders/export.csv")
def orders_csv(db: Session = Depends(get_db)):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["number", "created_at", "status", "customer", "country", "total", "currency", "tracking", "carrier", "note"])
    for o in db.query(Order).order_by(Order.id).all():
        t = o.tracking[-1] if o.tracking else None
        w.writerow([o.store_order_number, o.created_at.isoformat(timespec="seconds"), o.status, o.customer_name, o.ship_country_code, o.total, o.currency,
                    t.tracking_number if t else "", t.carrier if t else "", o.note])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="cheapedeal-orders.csv"'})


# ---- bulk product actions ------------------------------------------------------------------
@auth.post("/products/bulk", dependencies=[Depends(verify_csrf)])
async def products_bulk(request: Request, db: Session = Depends(get_db), rt=Depends(get_rt)):
    form = await request.form()
    ids = [int(x) for x in form.getlist("pid") if str(x).isdigit()]
    action, pct = str(form.get("action", "")), str(form.get("pct", "")).strip()
    if not ids or action not in ("activate", "deactivate", "markup"):
        flash(request, "error", "Tick some products and choose an action.")
        return back("/products")
    markup = None
    if action == "markup":
        try:
            markup = Decimal(pct)
            if markup < 0 or markup > 1000:
                raise ValueError
        except Exception:
            flash(request, "error", "Markup % must be a number from 0 to 1000.")
            return back("/products")
    done = failed = 0
    for p in db.query(Product).filter(Product.id.in_(ids)).all():
        try:
            if action == "markup":
                new = sell_price(Decimal(p.supplier_price), markup, S.get(db, "price_ending"))
                if new != Decimal(p.selling_price):
                    Y._push_price(rt, p, new)
                    p.selling_price = new
                p.strategy_managed = False
            else:
                p.active = action == "activate"
                Y._push_visible(rt, p, p.active and not p.auto_hidden)
            done += 1
        except StoreError:
            failed += 1
    db.commit()
    flash(request, "ok" if not failed else "warn", f"{done} product(s) updated" + (f", {failed} could not be changed in the store" if failed else "") + ".")
    return back("/products")


# ---- customer tracking page (no login; the token is the secret) ----------------------------
@router.get("/track/{token}", response_class=HTMLResponse)
def track(token: str, request: Request, db: Session = Depends(get_db)):
    o = db.query(Order).filter(Order.public_token == token).first() if len(token) >= 16 else None
    if o is None:
        raise HTTPException(404, "We could not find that order.")
    steps = [("received", "Order received"), ("submitted_to_supplier", "Sent to the seller"), ("supplier_confirmed", "Seller confirmed"), ("shipped", "Shipped"), ("delivered", "Delivered")]
    order_rank = {s: i for i, (s, _) in enumerate(steps)}
    cur = order_rank.get(o.status, 0 if o.status in ("validated", "pending_approval") else -1)
    last = next((t for t in reversed(o.tracking) if t.tracking_number), None)
    return request.app.state.templates.TemplateResponse(request, "track.html", {"o": o, "steps": steps, "cur": cur, "last": last, "user": None,
                                                                                 "cancelled": o.status == "cancelled"})


@router.get("/manifest.webmanifest")
def manifest():
    """v24.58: installable on Android (Chrome makes a real app icon from this). Public on purpose (a browser fetches it without the private cookie) - it holds no secret."""
    sc = lambda n, u, i: {"name": n, "short_name": n, "url": u, "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"}]}  # noqa: E731
    return JSONResponse({"id": "/?app=1", "name": "AIO Autonomous Business Framework", "short_name": "AIO", "description": "Apna business mobile se control karo",
                         "start_url": "/?app=1", "scope": "/", "display": "standalone", "orientation": "portrait", "lang": "hi-IN",
                         "background_color": "#F2F2EF", "theme_color": "#6A4CFF", "categories": ["business", "productivity"],
                         "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                                   {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                                   {"src": "/static/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
                                   {"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}],
                         "shortcuts": [sc("Orders", "/orders", ""), sc("Approvals", "/approvals", ""), sc("Alerts", "/alerts", ""), sc("Products", "/products", "")]},
                        media_type="application/manifest+json")


SW_JS = """// AIO app shell: no caching of admin pages (they are private and live); only a friendly offline page.
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate') return;
  e.respondWith(fetch(e.request).catch(() => new Response(
    '<meta name=viewport content="width=device-width"><body style="font-family:sans-serif;padding:2rem;text-align:center"><h2>Internet nahi hai</h2><p>Net chalu karke dobara kholo.</p><button onclick="location.reload()">Dobara try</button>',
    {headers: {'content-type': 'text/html; charset=utf-8'}})));
});
"""


@router.get("/sw.js")
def service_worker():
    from fastapi.responses import Response
    return Response(SW_JS, media_type="text/javascript", headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@auth.get("/mobileapp", response_class=HTMLResponse)
def mobileapp_page(request: Request, db: Session = Depends(get_db)):
    """v24.58: install this dashboard on an Android phone as an app (PWA)."""
    return page(request, db, "mobileapp.html", version=OPS.VERSION, link=request.session.pop("pair_link", ""), guest=request.session.pop("guest_link", ""), days=request.app.state.cfg.remember_days)


@auth.post("/mobileapp/pair", dependencies=[Depends(verify_csrf)])
def mobileapp_pair(request: Request, db: Session = Depends(get_db)):
    """v24.63: make a one-time, 10-minute phone link (no password inside). Shown once on the next page view."""
    from ..services import pairing
    base = str(request.base_url).rstrip("/")
    if request.app.state.cfg.is_prod and base.startswith("http://"):
        base = "https://" + base[7:]
    request.session["pair_link"] = f"{base}/pair/{pairing.create(db)}"
    return back("/mobileapp")


@auth.post("/mobileapp/guest", dependencies=[Depends(verify_csrf)])
def mobileapp_guest(request: Request, db: Session = Depends(get_db)):
    """v24.66: a one-hour, one-time link for ANOTHER person. It only opens the private gate (they then still need the username + password + 2FA)."""
    from ..services import pairing
    base = str(request.base_url).rstrip("/")
    if request.app.state.cfg.is_prod and base.startswith("http://"):
        base = "https://" + base[7:]
    request.session["guest_link"] = f"{base}/guest/{pairing.create(db, pairing.GUEST_KEY, pairing.GUEST_TTL)}"
    return back("/mobileapp")


@router.get("/guest/{token}", response_class=HTMLResponse)
def guest_confirm(token: str, db: Session = Depends(get_db)):
    from html import escape
    from ..services import pairing
    if not pairing.peek(db, token, pairing.GUEST_KEY):
        raise HTTPException(404, "Not Found")
    return HTMLResponse(f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Access</title>'
                        f'<body style="font-family:system-ui;max-width:26rem;margin:15vh auto;padding:0 1rem;text-align:center"><h2>Dashboard login page kholo</h2>'
                        f'<p>Aage username aur password aapko dene wale se lena hoga.</p>'
                        f'<form method="post" action="/guest/{escape(token)}"><button style="font-size:1.1rem;padding:.8rem 1.4rem">Aage badho</button></form></body>',
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"})


@router.post("/guest/{token}")
def guest_open(token: str, request: Request, db: Session = Depends(get_db)):
    from fastapi.responses import RedirectResponse
    from ..gate import COOKIE, cookie_value, slug_for
    from ..services import pairing
    app, cfg = request.app, request.app.state.cfg
    ip = request.client.host if request.client else "unknown"
    if app.state.limiter.blocked(ip):
        raise HTTPException(429, "Too many attempts")
    if not pairing.consume(db, token, pairing.GUEST_KEY):
        app.state.limiter.fail(ip)
        raise HTTPException(404, "Not Found")
    r = RedirectResponse("/login", status_code=303)
    r.set_cookie(COOKIE, cookie_value(cfg.secret_key, slug_for(cfg.internal_api_key, cfg.admin_gate)), max_age=12 * 3600, httponly=True, samesite="strict", secure=cfg.is_prod, path="/")
    r.headers["cache-control"] = "no-store"
    return r


@router.get("/pair/{token}", response_class=HTMLResponse)
def pair_confirm(token: str, db: Session = Depends(get_db)):
    """A GET only shows a button: WhatsApp/Chrome link previews fetch links by themselves and must not use the one-time link up."""
    from html import escape
    from ..services import pairing
    if not pairing.peek(db, token):
        raise HTTPException(404, "Not Found")
    return HTMLResponse(f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Phone jodo</title>'
                        f'<body style="font-family:system-ui;max-width:26rem;margin:15vh auto;padding:0 1rem;text-align:center"><h2>Is phone ko admin se jodo</h2>'
                        f'<p>Ye phone login ho jayega aur app ki tarah khula rahega. Sirf apna phone ho to dabao.</p>'
                        f'<form method="post" action="/pair/{escape(token)}"><button style="font-size:1.1rem;padding:.8rem 1.4rem">Haan, jodo</button></form></body>',
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"})


@router.post("/pair/{token}")
def pair_open(token: str, request: Request, db: Session = Depends(get_db)):
    """Public (the token is the credential): signs this phone in and opens the private gate, once."""
    from fastapi.responses import RedirectResponse
    from ..gate import COOKIE, cookie_value, slug_for
    from ..security import csrf_token
    from ..services import pairing
    app, cfg = request.app, request.app.state.cfg
    ip = request.client.host if request.client else "unknown"
    if app.state.limiter.blocked(ip):
        raise HTTPException(429, "Too many attempts")
    if not pairing.consume(db, token):
        app.state.limiter.fail(ip)
        raise HTTPException(404, "Not Found")
    app.state.limiter.reset(ip)
    request.session.clear()
    request.session["user"] = cfg.admin_username
    csrf_token(request)
    r = RedirectResponse("/", status_code=303)
    r.set_cookie(COOKIE, cookie_value(cfg.secret_key, slug_for(cfg.internal_api_key, cfg.admin_gate)), max_age=cfg.remember_days * 86400, httponly=True,
                 samesite="strict", secure=cfg.is_prod, path="/")
    r.headers["cache-control"] = "no-store"
    return r


# ---- returns, invoice, risk (profit & loss itself lives in services/pnl.py + routers/pnl.py, since v24.12) ---
from ..models import ReturnCase  # noqa: E402
from ..services import finance as FIN  # noqa: E402
from ..services import risk as RISK  # noqa: E402


@auth.post("/orders/{order_id}/ship-cost", dependencies=[Depends(verify_csrf)])
def order_ship_cost(order_id: int, request: Request, cost: str = Form(""), db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    if o is None:
        raise HTTPException(404, "Order not found")
    try:
        FIN.set_actual_ship_cost(db, o, cost)
        db.commit()
        flash(request, "ok", "Shipping cost saved.")
    except ValueError as e:
        flash(request, "error", str(e))
    return back(f"/orders/{order_id}")


@auth.get("/orders/{order_id}/invoice", response_class=HTMLResponse)
def order_invoice(order_id: int, request: Request, db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    if o is None:
        raise HTTPException(404, "Order not found")
    return request.app.state.templates.TemplateResponse(request, "invoice.html", {"o": o, "inv": FIN.invoice(db, o), "user": request.session.get("user")})


@auth.get("/returns", response_class=HTMLResponse)
def returns_page(request: Request, db: Session = Depends(get_db)):
    return page(request, db, "returns.html", rows=db.query(ReturnCase).order_by(ReturnCase.id.desc()).limit(200).all())


@auth.post("/orders/{order_id}/return", dependencies=[Depends(verify_csrf)])
def return_open(order_id: int, request: Request, reason: str = Form(""), db: Session = Depends(get_db)):
    o = db.get(Order, order_id)
    if o is None:
        raise HTTPException(404, "Order not found")
    try:
        FIN.open_return(db, o, reason, request.session.get("user", "admin"))
        db.commit()
        flash(request, "ok", "Return opened. Follow it on the Returns page.")
    except ValueError as e:
        db.rollback()
        flash(request, "error", str(e))
    return back("/returns")


@auth.post("/returns/{rid}/{to}", dependencies=[Depends(verify_csrf)])
def return_move(rid: int, to: str, request: Request, refund: str = Form(""), supplier_refund: str = Form(""), note: str = Form(""),
                db: Session = Depends(get_db), rt=Depends(get_rt)):
    r = db.get(ReturnCase, rid)
    if r is None:
        raise HTTPException(404, "Return not found")
    try:
        FIN.move_return(db, rt, r, to, refund=refund, supplier_refund=supplier_refund, note=note, actor=request.session.get("user", "admin"))
        db.commit()
        flash(request, "ok", "Return updated." + (" Remember to refund the customer in your store or payment provider: this page only records it." if to == "refunded" else ""))
    except ValueError as e:
        db.rollback()
        flash(request, "error", str(e))
    return back("/returns")


@auth.get("/risk", response_class=HTMLResponse)
def risk_page(request: Request, db: Session = Depends(get_db)):
    held = db.query(Order).filter(Order.risk_score > 0).order_by(Order.id.desc()).limit(50).all()
    return page(request, db, "risk.html", cfg=RISK.settings(db), held=held)


@auth.post("/risk", dependencies=[Depends(verify_csrf)])
async def risk_save(request: Request, db: Session = Depends(get_db)):
    errs = RISK.save_settings(db, {k: str(v) for k, v in (await request.form()).items()})
    if errs:
        flash(request, "error", "; ".join(errs))
    else:
        db.commit()
        flash(request, "ok", "Risk rules saved.")
    return back("/risk")
