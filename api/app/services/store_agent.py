"""v24.64: Store Manager AI. You type what you want in plain words ("saare POD products hata do", "mug ke daam 10% badhao", "ye product band karo");
the model of YOUR connected AI provider (Assistant page) decides which of these tools to call, and the tools really change the database.
Nothing is scripted: with no AI provider connected it refuses instead of pretending. Safety that stays: a backup before the first destructive change
of a run, products that have an order line are hidden instead of deleted (order history), hand-managed (manual_override) products are only touched
when you name their id."""
from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from ..models import OrderItem, Product
from . import assistant as AI
from . import pod_relist

log = logging.getLogger("cheapedeal.store_agent")

SYSTEM = ("Tum is online dukaan (AIO Autonomous Business Framework) ke Store Manager ho. Hinglish me, chhote jawab do. Kaam SIRF diye gaye tools se karo; "
          "jo tool ne bataya wahi sach hai, apni taraf se koi number ya kaam mat banao. Pehle find_products ya store_summary se dekho, phir badlo. "
          "Bade badlav (bahut saare products hatana) se pehle bhi sirf utna hi karo jitna user ne kaha. Aakhir me batao: kya kiya, kitna, kya nahi ho paya.")


def _tool(name, desc, props, req=()):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {"type": "object", "properties": props, "required": list(req)}}}


TOOLS = [
    _tool("store_summary", "Product counts by kind (pod/dropship) and status (listed/draft/hidden).", {}),
    _tool("find_products", "List products. Filters optional.", {"kind": {"type": "string", "enum": ["pod", "dropship", ""]}, "status": {"type": "string", "enum": ["listed", "draft", ""]},
                                                                "query": {"type": "string"}, "limit": {"type": "integer"}}),
    _tool("remove_products", "Delete products by id (a product with an order is hidden instead).", {"product_ids": {"type": "array", "items": {"type": "integer"}}}, ["product_ids"]),
    _tool("remove_matching", "Delete (or hide when it has orders) every product matching the filter. Manual products are skipped.",
          {"kind": {"type": "string", "enum": ["pod", "dropship", ""]}, "status": {"type": "string", "enum": ["listed", "draft", ""]}, "query": {"type": "string"}}),
    _tool("update_product", "Change one product: selling_price, title, description, active (false = hide from the website).",
          {"product_id": {"type": "integer"}, "selling_price": {"type": "number"}, "title": {"type": "string"}, "description": {"type": "string"}, "active": {"type": "boolean"}}, ["product_id"]),
    _tool("scale_prices", "Raise or lower selling price of all matching products by percent (e.g. 10 or -5).",
          {"percent": {"type": "number"}, "kind": {"type": "string", "enum": ["pod", "dropship", ""]}, "query": {"type": "string"}}, ["percent"]),
    _tool("reset_pod", "Start the POD framework from zero: remove all POD products and designs (backup first; products with orders are only hidden).", {}),
]


class _Ctx:
    def __init__(self, db: Session, cfg):
        self.db, self.cfg, self.backed = db, cfg, False

    def backup_once(self):
        if not self.backed:
            pod_relist.backup(self.cfg, self.db)
            self.backed = True

    def q(self, a: dict):
        q = self.db.query(Product)
        if a.get("kind"):
            q = q.filter(Product.kind == a["kind"])
        if a.get("status"):
            q = q.filter(Product.listing_status == a["status"])
        if a.get("query"):
            q = q.filter(Product.title.ilike(f"%{str(a['query'])[:80]}%"))
        return q

    def remove(self, products: list[Product]) -> dict:
        used = {r[0] for r in self.db.query(OrderItem.product_id).filter(OrderItem.product_id.isnot(None)).distinct().all()}
        gone = [p for p in products if p.id not in used]
        keep = [p for p in products if p.id in used]
        if products:
            self.backup_once()
        pod_relist._remove(self.db, gone)
        for p in keep:
            p.listing_status, p.active = "draft", False
        self.db.commit()
        return {"deleted": len(gone), "hidden_because_orders": len(keep)}

    def run(self, name: str, a: dict) -> str:
        db = self.db
        if name == "store_summary":
            out: dict = {}
            for p in db.query(Product.kind, Product.listing_status, Product.active).all():
                k = f"{p[0]}/{p[1]}{'' if p[2] else '/hidden'}"
                out[k] = out.get(k, 0) + 1
            return json.dumps(out)
        if name == "find_products":
            rows = self.q(a).order_by(Product.id.desc()).limit(max(1, min(int(a.get("limit") or 20), 50))).all()
            return json.dumps([{"id": p.id, "title": p.title[:70], "kind": p.kind, "status": p.listing_status, "active": p.active, "price": str(p.selling_price), "cost": str(p.supplier_price),
                                "manual": p.manual_override} for p in rows])
        if name == "remove_products":
            ids = [int(i) for i in (a.get("product_ids") or [])][:500]
            return json.dumps(self.remove(db.query(Product).filter(Product.id.in_(ids)).all()))
        if name == "remove_matching":
            if not any(a.get(k) for k in ("kind", "status", "query")):
                return "Refused: give at least one filter (kind, status or query). To remove one product use remove_products."
            return json.dumps(self.remove([p for p in self.q(a).all() if not p.manual_override]))
        if name == "update_product":
            p = db.get(Product, int(a.get("product_id", 0)))
            if p is None:
                return "Product not found"
            if "selling_price" in a:
                try:
                    v = Decimal(str(a["selling_price"]))
                except InvalidOperation:
                    return "Bad price"
                if v <= 0:
                    return "Price must be above 0"
                p.selling_price = v.quantize(Decimal("0.01"))
                p.manual_override = True  # a hand-set price must not be undone by the auto-pricing agents
            for k in ("title", "description"):
                if a.get(k):
                    setattr(p, k, str(a[k])[:255 if k == "title" else 4000])
            if "active" in a:
                p.active = bool(a["active"])
                if not p.active:
                    p.listing_status = "draft"
            db.commit()
            return f"Updated product {p.id}"
        if name == "scale_prices":
            f = Decimal(str(a.get("percent", 0)))
            if f <= Decimal("-90") or f > Decimal("500"):
                return "Percent out of range (-90..500)"
            rows = [p for p in self.q(a).all() if not p.manual_override]
            self.backup_once()
            for p in rows:
                p.selling_price = (Decimal(str(p.selling_price)) * (Decimal(100) + f) / 100).quantize(Decimal("0.01"))
            db.commit()
            return f"Price changed for {len(rows)} products by {f}%"
        if name == "reset_pod":
            self.backed = True  # reset_pod makes its own backup
            return json.dumps(pod_relist.reset_pod(db, self.cfg))
        return f"Unknown tool {name}"


def run(db: Session, cfg, prompt: str) -> dict:
    """-> {"reply", "steps"}. Raises AI.AIError when no AI provider is connected or it fails (no scripted fallback)."""
    if not AI.configured(db):
        raise AI.AIError("Pehle Assistant page par apna AI provider (Base URL + key + model) jodo. Bina AI ke ye manager kaam nahi karta.")
    from . import catalog as _cat
    _cat.backfill_pod_kind(db)
    c = AI.config(db)
    ctx = _Ctx(db, cfg)
    last = None
    for m in AI._order(c, True):
        try:
            text, steps = AI.call_agentic(c, m, SYSTEM, prompt[:2000], TOOLS, ctx.run, max_steps=8)
            return {"reply": text, "steps": steps, "model": m}
        except AI.AIError as e:
            last = e
            if ctx.backed:  # something was already changed: never repeat it with another model
                raise
    raise last or AI.AIError("Koi model chuna nahi hai")
