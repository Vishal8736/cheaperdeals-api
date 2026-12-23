"""Endpoints called only by n8n (X-Internal-Key). n8n = scheduler + error handler; the rules live in services/."""
from __future__ import annotations

import json
from typing import Optional

from ..version import VERSION
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..models import Connection
from ..security import require_internal_key
from ..services.job_runner import run_job
from ..services.alerts import raise_alert
from .deps import get_db, get_rt

router = APIRouter(prefix="/internal", dependencies=[Depends(require_internal_key)])


def _job(name: str):
    def endpoint(db: Session = Depends(get_db), rt=Depends(get_rt)):
        return run_job(db, rt, name, trigger="n8n")
    return endpoint


for _path, _name in (("process-pending", "process_pending"), ("intake-sweep", "intake_sweep"), ("tracking-sync", "tracking_sync"),
                     ("stock-price-sync", "stock_price_sync"), ("reconcile", "reconcile"), ("strategy-run", "strategy_run"), ("maintenance", "maintenance"),
                     ("price-watch", "price_watch"), ("playbook", "playbook_run"), ("ai-review", "ai_review"), ("heartbeat", "heartbeat"), ("catalog", "catalog_run"), ("affiliate", "affiliate_run"), ("earnings", "earnings_run"), ("pod", "pod_run"), ("pod-manager", "pod_manager_run"), ("pod-care", "pod_care_run"), ("site-watch", "site_watch_run"), ("store-agents", "store_agents_run"), ("ebook", "ebook_run"), ("traffic", "traffic_run"), ("support", "support_run"), ("browser", "browser_run")):
    router.add_api_route(f"/jobs/{_path}", _job(_name), methods=["POST"], name=f"job_{_name}")


class AlertIn(BaseModel):
    workflow: str = "n8n"
    message: str
    level: str = "error"
    order_id: Optional[int] = None


@router.post("/alerts")
def post_alert(body: AlertIn, db: Session = Depends(get_db), rt=Depends(get_rt)):
    """n8n's global Error Workflow posts here -> alerts table + Telegram."""
    a = raise_alert(db, rt.notifier, level=body.level if body.level in {"info", "warning", "error"} else "error",
                    source=f"n8n: {body.workflow}", message=body.message, order_id=body.order_id,
                    dedupe_key=f"n8n-{body.workflow}-{body.message[:60]}", dedupe_hours=1, public_url=rt.cfg.public_url)
    return {"ok": True, "created": a is not None}


class PriceIn(BaseModel):
    product: str  # product id or SKU
    market: str   # market code, e.g. US
    price: str    # shelf price in that market's currency, tax included
    url: str = ""


@router.post("/strategy/prices")
def post_market_price(body: PriceIn, db: Session = Depends(get_db)):
    """A scraper / n8n workflow pushes what a product sells for in a market. Treated as untrusted when the gap looks absurd."""
    from fastapi import HTTPException
    from ..models import Market
    from ..services import strategy as ST
    try:
        ST.seed_markets(db)
        p = ST.find_product(db, body.product)
        m = db.query(Market).filter(Market.code == body.market.strip().upper()).first()
        if m is None:
            raise ValueError(f"unknown market '{body.market}'")
        ST.record_price(db, p, m, body.price, url=body.url, source="api")
    except ValueError as e:
        raise HTTPException(422, str(e))
    db.commit()
    return {"ok": True}


class OfferIn(BaseModel):
    title: str
    price: str
    currency: str = "INR"
    source: str = ""
    url: str = ""
    moq: str = "1"
    qty: str = "100"
    weight_kg: str = "0"
    origin: str = "IN"
    seller: str = ""
    email: str = ""
    phone: str = ""
    category: str = ""
    single_ok: bool = False
    target_market: str = ""
    target_price: str = ""




class EngineStartIn(BaseModel):
    live: bool = False
    site_url: str = ""


@router.post("/engine/start")
def engine_start(body: EngineStartIn, request: Request, db: Session = Depends(get_db)):
    """Called by the launcher (the owner's own copy of this app) after it hosts the store: Start the engine here.
    live=true also turns Rehearsal OFF (never the other way round); the shipping method falls back to AUTO."""
    from ..services import engine
    from ..services import settings_service as S
    if body.site_url.startswith("https://"):
        S.set_value(db, "shop_site_url", body.site_url.rstrip("/"))
    engine.start(db, "launcher")
    if body.live:
        if not S.get(db, "default_logistic_name", "").strip():
            S.set_value(db, "default_logistic_name", "AUTO")
        S.set_value(db, "dry_run", "false")
    db.commit()
    sched = getattr(request.app.state, "scheduler", None)
    if sched is not None:
        sched.kick()
    return {"ok": True, "running": engine.running(db), "dry_run": S.get_bool(db, "dry_run")}


@router.get("/engine/status")
def engine_status(request: Request, db: Session = Depends(get_db)):
    from ..services import engine
    from ..services import settings_service as S
    from ..models import AgentEvent, Product
    from ..services import autocatalog
    c = autocatalog.counts(db)
    err = db.query(AgentEvent).filter(AgentEvent.agent == "catalog", AgentEvent.level == "warn").order_by(AgentEvent.id.desc()).first()
    last = db.query(AgentEvent).filter(AgentEvent.agent == "catalog").order_by(AgentEvent.id.desc()).first()
    cj_key = None
    try:
        from ..services import autocatalog as _ac
        cj_key = not isinstance(_ac.C.supplier_adapter(request.app.state.rt, 0), _ac.MockSupplier)
    except Exception:  # an odd config must never break the status call
        pass
    return {"running": engine.running(db), "dry_run": S.get_bool(db, "dry_run"), "products": db.query(Product).count(), "listed": c["listed"],
            "catalog_error": (err.message[:160] if err and c["listed"] == 0 else ""), "catalog_last": (last.message[:160] if last else ""),
            "cj_key": cj_key, "connection_types": [t for (t,) in db.query(Connection.type).filter(Connection.enabled.is_(True)).distinct()], "version": VERSION}


@router.get("/activity")
def activity_text(hours: int = 24, db: Session = Depends(get_db)):
    """This server's activity journal (v24.39): the local app shows it next to its own, because Render has a separate database."""
    from ..services import activity
    from ..services.diag import redact
    return {"text": redact(activity.report(db, max(1, min(int(hours), 168)), events=25))}


class CjKeyIn(BaseModel):
    key: str


@router.post("/cj-key")
def set_cj_key(body: CjKeyIn, request: Request, db: Session = Depends(get_db)):
    """The launcher (owner's own copy) hands the CJ key to a Render server that was created before the key existed. Same private key as /engine/start."""
    from ..services import bootstrap
    ok, msg = bootstrap.set_cj_key(db, request.app.state.connectors, body.key)
    if ok:
        sched = getattr(request.app.state, "scheduler", None)
        if sched is not None:
            sched.kick()
    return {"ok": ok, "message": msg[:200]}


@router.get("/backup-json")
def backup_json(request: Request):
    """The launcher (owner's own copy) downloads a full JSON copy of the database before it replaces the server's code (v24.35). Same private key as /engine/start."""
    import gzip
    from fastapi.responses import Response
    from ..services import ops
    import io
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:  # v24.56: written piece by piece, not as one huge string
        for chunk in json.JSONEncoder(default=str).iterencode(ops.export_json(request.app.state.database)):
            gz.write(chunk.encode())
    data = buf.getvalue()
    if len(data) > ops.MAX_EXPORT_BYTES:
        return Response(status_code=413)
    return Response(content=data, media_type="application/gzip")


class ConnIn(BaseModel):
    type: str
    name: str
    config: dict = {}
    secrets: dict = {}


@router.post("/connection")
def add_connection(body: ConnIn, request: Request, db: Session = Depends(get_db)):
    """Only the POD suppliers the launcher knows (printful/printify): create the connection here with THIS server's own key and test it. No overwrite of an existing one."""
    if body.type not in ("pod_printful", "pod_printify"):
        return {"ok": False, "message": "type not allowed"}
    m = request.app.state.connectors
    if db.query(Connection).filter(Connection.type == body.type).first():
        return {"ok": True, "message": "already there"}
    if m.type(body.type) is None:
        return {"ok": False, "message": "type not installed here"}
    conn = m.save(db, conn=None, kind="supplier", type_key=body.type, name=body.name, cfg={k: str(v) for k, v in body.config.items()}, sec={k: str(v) for k, v in body.secrets.items()})
    ok, msg = m.test(db, conn)
    db.commit()
    return {"ok": ok, "message": msg[:200]}


class AdminLoginIn(BaseModel):
    username: str
    password: str


@router.post("/admin-login")
def admin_login(body: AdminLoginIn, db: Session = Depends(get_db)):
    """The owner's PC sets this server's admin login (v24.47). Stored as a bcrypt hash; the env password stays as a fallback only until this is set."""
    from ..security import hash_password
    from ..services import settings_service as S
    if len(body.username) < 3 or len(body.password) < 10 or len(body.username) > 64 or len(body.password) > 72:
        return {"ok": False, "error": "username 3-64, password 10-72 characters"}
    S.set_value(db, "admin_login_ov", json.dumps({"user": body.username, "hash": hash_password(body.password)}))
    db.commit()
    return {"ok": True}


@router.post("/face-reset")
def face_reset(db: Session = Depends(get_db)):
    """Lost phone/PC? The owner's PC clears all face-lock devices of this server (v24.47)."""
    from ..services import face as F
    F.save(db, [])
    return {"ok": True}


@router.post("/businesses")
def businesses(body: dict, db: Session = Depends(get_db)):
    """The owner's PC says which businesses run on this server (affiliate / pod / dropship / ebook) (v24.49)."""
    from ..services import mode as MODE
    on = {str(x) for x in (body.get("on") or []) if isinstance(body, dict)}
    for k in MODE.KEYS:
        MODE.set_on(db, k, k in on)
    db.commit()
    return {"ok": True, "on": sorted(k for k in MODE.KEYS if MODE.is_on(db, k))}


@router.post("/aigw-config")
def aigw_config(body: dict, db: Session = Depends(get_db)):
    """The owner's PC sends its free AI provider keys here (this server runs the agents and has its own database) (v24.48)."""
    from ..services import aigw
    return {"ok": True, "keys": aigw.import_(db, body if isinstance(body, dict) else {})}
