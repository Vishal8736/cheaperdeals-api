from __future__ import annotations

import json
import os
import logging
from contextlib import asynccontextmanager
from datetime import timezone
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import text
from starlette.middleware.sessions import SessionMiddleware

from .adapters.mock_store import MockStore
from .adapters.mock_supplier import MockSupplier
from .adapters.no_supplier import NoSupplier
from .adapters.telegram import NullNotifier, TelegramNotifier
from .adapters.woocommerce import WooCommerceStore
from .version import VERSION
from .config import Config, get_config
from .connectors.manager import ConnectorManager
from .db import Database
from .security import LoginLimiter, NotAuthenticated, csrf_token, hash_password
from .services import settings_service as S
from .services.orders import Runtime

BASE = Path(__file__).parent
log = logging.getLogger("cheapedeal")


def build_runtime(cfg: Config, database: Database) -> Runtime:
    # Only tests (and an explicit ENABLE_DEV_TOOLS=true practice run) get the simulated supplier. A real run without a connected supplier gets NoSupplier,
    # which refuses honestly instead of inventing 'supplier orders'.
    supplier = MockSupplier() if (cfg.app_env == "test" or cfg.enable_dev_tools) else NoSupplier()
    store = (WooCommerceStore(cfg.woo_base_url, cfg.woo_consumer_key, cfg.woo_consumer_secret, cfg.woo_webhook_secret)
             if cfg.store_backend == "woocommerce" else MockStore())
    notifier = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id) if cfg.telegram_bot_token else NullNotifier()
    return Runtime(cfg=cfg, supplier=supplier, store=store, notifier=notifier)


def create_app(cfg: Config | None = None, runtime: Runtime | None = None) -> FastAPI:
    cfg = cfg or get_config()
    cfg.validate()
    from .services import ops as _ops
    _restore_msg = _ops.apply_pending_restore(cfg)  # v24: a staged restore swaps the file in here, BEFORE anything opens it
    if _restore_msg:
        logging.getLogger("cheapedeal").warning(_restore_msg)
    from .services import db_snapshot as _snap
    _snap.restore_if_missing(cfg.database_url, cfg.secret_key)  # v24.76: fresh Render disk -> bring the last Vercel Blob snapshot back
    database = Database(cfg.database_url)
    if database.fallback_reason:
        _snap.restore_if_missing(database.url, cfg.secret_key)
        database = Database(database.url)
    from .services import diag as _diag
    mcp_holder: dict = {}  # filled in below, after app.state.rt/database/cfg exist; lifespan reads it as a closure

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.create_all()
        try:
            from .services import catalog as _cat
            with database.session() as _s:
                _n = _cat.backfill_pod_kind(_s)
                _s.commit()
            if _n:
                log.info("POD products re-labelled kind=pod: %s", _n)
        except Exception as _e:  # never block start-up
            log.warning("pod kind backfill skipped: %s", _e)
        try:
            if os.getenv("CHEAPEDEAL_ONLINE_FILE"):  # v24.75: this PC only syncs to Render; the POD data lives on the server, which does its own one-time reset
                raise RuntimeError("sync-only local app")
            from .services import pod_relist as _pr
            with database.session() as _s:
                _r = _pr.reset_once(_s, cfg)
                _s.commit()
            if _r.get("done"):
                log.warning("v24.70: POD framework reset once (fresh start)")
        except Exception as _e:  # never block start-up
            if "sync-only" not in str(_e):
                log.warning("POD one-time reset skipped: %s", _e)
        _diag.install(database, cfg.app_env)
        log.info("App start: env=%s, database=%s", cfg.app_env, "postgres" if cfg.database_url.startswith("postgres") and not database.fallback_reason else "sqlite")
        if cfg.app_env != "test":
            _snap.start_loop(getattr(database, "url", cfg.database_url) if database.fallback_reason else cfg.database_url, cfg.secret_key)
        from contextlib import AsyncExitStack
        mcp_stack = AsyncExitStack()
        if mcp_holder.get("mcp") is not None:  # v24.25: the MCP sub-app's own session manager must run inside OUR lifespan
            await mcp_stack.enter_async_context(mcp_holder["mcp"].session_manager.run())
        with database.session() as s:
            S.ensure_defaults(s, cfg)
            from .services import strategy as _st
            _st.seed_markets(s)
        with database.session() as s:
            from .services import bootstrap as _bs
            _bs.disable_removed_connections(s, app.state.connectors)
            log.info("CJ: %s", _bs.ensure_cj(s, app.state.connectors, cfg.cj_api_key))
        _online_file = os.getenv("CHEAPEDEAL_ONLINE_FILE", "") if cfg.app_env != "test" else ""
        if _online_file:  # v24.46: online-only start: just sync everything once and tell the launcher; no agents, no self-tests run on this PC
            import threading
            from .services import online as _online
            threading.Thread(target=_online.run_once, args=(database.SessionLocal, _online_file), name="online-sync", daemon=True).start()
            _auto_stop = threading.Event()
        elif cfg.app_env != "test":  # test the connected supplier in the background so it shows 'Connected' (ready) by itself
            import threading
            threading.Thread(target=_bs.verify_suppliers, args=(database, app.state.connectors), name="supplier-selftest", daemon=True).start()
            from .services import launch as _launch  # v24.29: a new version is sent to GitHub/Render/Vercel by itself (needs a first successful Start)
            _auto_stop = _launch.auto_sync_later(database.SessionLocal)
        sched = None
        if cfg.internal_scheduler:
            from .scheduler import Scheduler
            sched = Scheduler(database, app.state.rt)
            sched.start()
        app.state.scheduler = sched
        from .services import keepalive as _ka
        ka = _ka.start(cfg.keepalive_url) if cfg.app_env != "test" else None
        yield
        try:  # the Obscura browser (if this app started it) must not outlive the app
            from .services import browser_agent, obscura
            browser_agent.drop_session()
            obscura.stop_server()
        except Exception:
            pass
        log.info("App stop")
        if cfg.app_env != "test":
            _auto_stop.set()
        _diag.flush()
        if ka is not None:
            ka.set()
        if sched is not None:
            sched.stop()
        await mcp_stack.aclose()

    app = FastAPI(title="AIO Autonomous Business Framework", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.database = database
    app.state.rt = runtime or build_runtime(cfg, database)
    from .services import mcpserver as _mcpsvc
    _mcp_asgi, _mcp_instance = _mcpsvc.build_app(app)  # v24.25: advanced MCP server (see services/mcpserver.py)
    app.mount(_mcpsvc.MOUNT_PATH, _mcp_asgi)
    mcp_holder["mcp"] = _mcp_instance
    from .services import mailer as _mailer
    _mailer.SECRET_KEY = cfg.secret_key
    from .services import pricefeed as _pf
    _pf.SECRET_KEY = cfg.secret_key
    from .services import assistant as _ai
    _ai.SECRET_KEY = cfg.secret_key
    from .services import aigw as _aigw
    _aigw.SESSION_FACTORY = database.SessionLocal
    from .services import traffic as _tr
    _tr.SECRET_KEY = cfg.secret_key
    app.state.connectors = ConnectorManager(database, cfg.secret_key, cfg.connectors_path, allow_files=cfg.allow_connector_upload)
    app.state.connectors.allow_demo = cfg.app_env == "test" or cfg.enable_dev_tools
    if app.state.rt.connectors is None:
        app.state.rt.connectors = app.state.connectors
    app.state.limiter = LoginLimiter(database=database)
    app.state.admin_hash = cfg.admin_password_hash or hash_password(cfg.admin_password)

    from .i18n import HinglishMiddleware
    HinglishMiddleware.default = "en" if cfg.app_env == "test" else "hi"
    app.add_middleware(HinglishMiddleware)  # added first = runs inside the session middleware, so it can read the language choice
    app.add_middleware(SessionMiddleware, secret_key=cfg.secret_key, session_cookie="cd_session",
                       https_only=cfg.is_prod, same_site="lax", max_age=cfg.remember_days * 24 * 3600)

    if cfg.shop_origins.strip():  # only needed if the website calls this server directly instead of through Vercel's /api rewrite
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in cfg.shop_origins.split(",") if o.strip()],
                           allow_methods=["GET", "POST"], allow_headers=["Content-Type", "If-None-Match"], max_age=86400)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # same 3 headers hosting.py already sends on the storefront (Vercel) - this admin app (login, API keys, settings) was missing them.
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return resp

    @app.middleware("http")
    async def mcp_gate(request: Request, call_next):
        # The real MCP protocol endpoint (_mcpsvc.MOUNT_PATH) is PUBLIC - an external MCP client like Claude Code
        # can't do cookie/session login, so it never goes through require_login/verify_csrf. It is gated here
        # instead, before the mounted sub-app ever sees the request: 404 when the feature is switched off (so an
        # outside scanner gets as little as possible to fingerprint), 401 when the Bearer token is missing/wrong.
        path = request.url.path
        if path == _mcpsvc.MOUNT_PATH or path.startswith(_mcpsvc.MOUNT_PATH + "/"):
            db = request.app.state.database.SessionLocal()
            try:
                if not _mcpsvc.is_on(db):
                    return Response(status_code=404)
                auth = request.headers.get("authorization", "")
                token = auth[7:] if auth.lower().startswith("bearer ") else ""
                token = token or request.query_params.get("key", "")  # v24.31: the one-link connect (?key=...) for MCP clients
                if not _mcpsvc.verify_token(db, token):
                    return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            finally:
                db.close()
        return await call_next(request)

    if cfg.private_gate:  # v24.45: added after the other middleware = outermost = runs first
        from .gate import PrivateGate
        app.add_middleware(PrivateGate, cfg=cfg)

    from .services import shop as _shop
    _shop.configure(cfg.secret_key)

    templates = Jinja2Templates(directory=str(BASE / "templates"))
    tz = cfg.tzinfo

    def money(v) -> str:
        try:
            return f"{cfg.currency_symbol}{Decimal(v):,.2f}"
        except Exception:
            return "-"

    def dt(v, fmt: str = "%d %b, %H:%M") -> str:
        if not v:
            return "-"
        return v.replace(tzinfo=timezone.utc).astimezone(tz).strftime(fmt)

    def label(state: str) -> str:
        return {"submitted_to_supplier": "With supplier", "supplier_confirmed": "Supplier confirmed",
                "pending_approval": "Needs approval", "failed_manual": "Needs you", "failed_retry": "Retrying",
                }.get(state, state.replace("_", " ").capitalize())

    def num(v) -> str:
        try:
            t = format(Decimal(v).normalize(), "f")
        except Exception:
            return str(v)
        return t

    # v24.9: a handful of small side-business pages (earnings/pod/ebook/browser/traffic/support/website) were printing
    # their own raw internal status word (e.g. "paid", "done", "needs_human") straight into a chip, in both English and
    # Hinglish mode - never translated, never made readable. One shared filter + word list, same pattern as `label` above.
    STATUS_WORDS = {
        "pending": "Pending", "approved": "Approved", "paid": "Paid", "declined": "Declined",
        "created": "Created", "listed": "Listed", "error": "Error", "draft": "Draft", "hidden": "Hidden",
        "published": "Published", "cancelled": "Cancelled", "refunded": "Refunded", "queued": "Queued",
        "running": "Running", "needs_human": "Needs a human", "done": "Done", "sent": "Sent",
        "open": "Waiting for reply", "answered": "Answered", "closed": "Closed",
    }

    def st(state: str) -> str:
        return STATUS_WORDS.get(state, state.replace("_", " ").capitalize())

    def tojson(v) -> Markup:
        """v24.13: safely embed a Python value as a JS literal inside a <script> tag (used by the /coder IDE tab
        to hand its file tree + pending-suggestions map to client-side JS) - escapes the few characters that could
        otherwise break out of the surrounding <script> block or get HTML-interpreted.

        v24.15 bugfix: this used to return a plain str, which Jinja2's autoescaping (on by default for .html
        templates) then ALSO HTML-entity-escaped on top of - turning every `"` from json.dumps into `&#34;` in the
        final page. That is valid inside an HTML ATTRIBUTE, but inside a literal <script> block the browser does
        NOT decode HTML entities, so the actual JS source became `var IDE_TREE = {&#34;name&#34;: ...}` - a syntax
        error ("Unexpected token '&'") that silently killed the WHOLE inline script, including buildTree(), the
        editor, Save/Delete and the chat panel - the entire IDE tab has not actually worked in a real browser since
        it shipped, even though every template-content/route-level test here kept passing (none of them execute
        JS). Found by actually loading /coder in a real browser and checking for console errors, not by reading
        the template. Wrapping the result in Markup() tells Jinja this string is already final output, so it is
        emitted as-is instead of being escaped a second time."""
        return Markup(json.dumps(v, ensure_ascii=False)
                      .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))

    templates.env.filters.update(money=money, dt=dt, label=label, num=num, st=st, tojson=tojson)
    templates.env.globals.update(cfg=cfg, csrf_token=csrf_token)
    app.state.templates = templates

    app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

    import time as _time

    QUIET = ("/static", "/ping", "/health", "/favicon", "/manifest", "/diagnostics", "/internal/engine/status")

    @app.middleware("http")
    async def _trace_requests(request: Request, call_next):
        """Gives every request an ID (X-Request-ID), logs crashes with the full trace, and shows the person an Error ID instead of a blank page."""
        rid = _diag.new_ref()
        request.state.rid = rid
        path = request.url.path
        t0 = _time.time()
        try:
            resp = await call_next(request)
        except Exception:
            logging.getLogger("cheapedeal.web").exception("%s %s crashed", request.method, path, extra={"cat": "web", "ref": rid, "path": path})
            wants_html = "text/html" in request.headers.get("accept", "") and not path.startswith(("/internal", "/webhooks", "/api"))
            msg = f"Kuch gadbad ho gayi. Error ID: {rid}. Admin ho to Diagnostics page par ye ID dhundo (ya ID mujhe bhejo)."
            if wants_html:
                resp = templates.TemplateResponse(request, "error.html", {"code": 500, "message": msg, "user": None}, status_code=500)
            else:
                resp = JSONResponse({"detail": "internal error", "error_id": rid}, status_code=500)
            resp.headers["X-Request-ID"] = rid
            return resp
        secs = _time.time() - t0
        resp.headers["X-Request-ID"] = rid
        if not path.startswith(QUIET):
            lg = logging.getLogger("cheapedeal.web")
            extra = {"cat": "web", "ref": rid, "path": path}
            if resp.status_code >= 500:
                lg.error("%s %s -> %s (%.1fs)", request.method, path, resp.status_code, secs, extra=extra)
            elif resp.status_code in (401, 403) and request.method != "GET":
                lg.warning("%s %s -> %s (blocked: login/CSRF/permission)", request.method, path, resp.status_code, extra={**extra, "cat": "security"})
            elif secs > (12 if request.method == "POST" and path.startswith(("/keys/", "/website/", "/engine/", "/agents/", "/catalog/auto", "/ai/")) else 3):
                lg.warning("slow request %s %s took %.1fs", request.method, path, secs, extra=extra)  # (key tests, hosting and agent runs are slow on purpose)
        return resp

    @app.exception_handler(NotAuthenticated)
    async def _not_auth(request: Request, exc: NotAuthenticated):
        if request.headers.get("hx-request"):
            return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(HTTPException)
    async def _http_exc(request: Request, exc: HTTPException):
        wants_html = "text/html" in request.headers.get("accept", "") and not request.url.path.startswith(("/internal", "/webhooks"))
        if wants_html and exc.status_code in {403, 404}:
            return templates.TemplateResponse(request, "error.html", {"code": exc.status_code, "message": exc.detail, "user": None},
                                              status_code=exc.status_code)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.api_route("/ping", methods=["GET", "HEAD"], include_in_schema=False)
    def ping():
        """Keep-alive target: no database, no work. A free pinger (GitHub Actions / UptimeRobot) calls this every ~10 minutes."""
        return Response("ok", media_type="text/plain", headers={"Cache-Control": "no-store"})

    _schema_cache: dict = {"at": 0.0, "miss": None}

    @app.get("/health")
    def health(schema: int = 0):
        """Plain: DB answers + version (fast; used by Start and pingers). ?schema=1 also compares the database columns with this version's models
        (slower on a remote database, so cached for 5 minutes). v24.34 ran that check on EVERY call and made /health time out on Neon (fixed v24.36)."""
        try:
            with database.session() as s:
                s.execute(text("SELECT 1"))
        except Exception as e:
            return JSONResponse({"ok": False, "db": str(e)[:100], "version": VERSION}, status_code=503)  # v24.76: version even when the DB is down, so the launcher can tell the new code is live
        out = {"ok": True, "version": VERSION}
        if database.fallback_reason:
            out["db_fallback"] = database.fallback_reason  # v24.76: Postgres was down at start-up; running on local SQLite
        if schema:
            import time as _t
            if _t.time() - _schema_cache["at"] > 300:
                try:
                    _schema_cache["miss"] = database.schema_missing()
                except Exception:
                    _schema_cache["miss"] = None
                _schema_cache["at"] = _t.time()
            miss = _schema_cache["miss"]
            out.update({"schema_ok": None if miss is None else not miss, "schema_missing": (miss or [])[:10]})
        return out

    from .routers import diagnostics as diag_ui, host, keys as keys_ui, links as links_ui, platforms as platforms_ui, shop_api, support as support_ui, vpshost as vpshost_ui, mcpui, website, agents_ui, analytics, assistant, auth, email as email_ui, catalog, connect, feed, internal, ops, playbook, programs, earnings as earnings_ui, business as business_ui, pod as pod_ui, storeagent as storeagent_ui, frameworks as frameworks_ui, podstudio as podstudio_ui, podfinder as podfinder_ui, podmanager as podmgr_ui, ebook as ebook_ui, ebook_api, browser as browser_ui, blog_api, traffic as traffic_ui, pnl as pnl_ui, video as video_ui, ads as ads_ui, strategy, ui, users, webhooks, coder as coder_ui, face as face_ui, aiapi as aiapi_ui, aigw_ui
    app.include_router(auth.router)
    app.include_router(aiapi_ui.router)
    app.include_router(aigw_ui.router)
    app.include_router(face_ui.login_router)
    app.include_router(face_ui.router)
    app.include_router(webhooks.router)
    app.include_router(internal.router)
    app.include_router(feed.router)
    app.include_router(ops.router)
    app.include_router(ops.auth)
    app.include_router(ops.api)
    app.include_router(programs.router)
    app.include_router(earnings_ui.router)
    app.include_router(business_ui.router)
    app.include_router(pod_ui.router)
    app.include_router(storeagent_ui.router)
    app.include_router(frameworks_ui.router)
    app.include_router(podstudio_ui.router)
    app.include_router(podfinder_ui.router)
    app.include_router(podmgr_ui.router)
    app.include_router(ebook_ui.router)
    app.include_router(ebook_api.router)
    app.include_router(browser_ui.router)
    app.include_router(blog_api.router)
    app.include_router(traffic_ui.router)
    app.include_router(pnl_ui.router)
    app.include_router(video_ui.router)
    app.include_router(ads_ui.router)
    app.include_router(catalog.router)  # before ui: /products/list-on-store must win over /products/{pid}
    app.include_router(users.router)
    app.include_router(ui.router)
    app.include_router(agents_ui.router)
    app.include_router(coder_ui.router)
    app.include_router(connect.router)
    app.include_router(analytics.router)
    app.include_router(strategy.router)
    app.include_router(playbook.router)
    app.include_router(assistant.router)
    app.include_router(email_ui.router)
    app.include_router(shop_api.router)
    app.include_router(website.router)
    app.include_router(host.router)
    app.include_router(diag_ui.router)
    app.include_router(keys_ui.router)
    app.include_router(platforms_ui.router)
    app.include_router(links_ui.router)
    app.include_router(vpshost_ui.router)
    app.include_router(mcpui.router)
    app.include_router(support_ui.router)
    return app


def app_factory() -> FastAPI:  # uvicorn --factory app.main:app_factory
    return create_app()


class _LazyApp:
    """`uvicorn app.main:app` works without importing config at import time (tests build apps with create_app)."""

    def __init__(self) -> None:
        self._app: FastAPI | None = None

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app()
        await self._app(scope, receive, send)


app = _LazyApp()
