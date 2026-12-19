"""Print-on-demand suppliers: you design products inside the POD company's own dashboard, we import them, sell them on your website, and when a
customer pays we send the order to the POD company, which prints and ships it (same flow as a dropship supplier).

Printful: endpoints and order fields from Printful's developer docs (store/products, orders, @external_id). The base-cost lookup
(/products/variant/{id}) is from memory of their catalog API. Printify: shops/products/orders paths and the order body from Printify's OpenAPI file.
None of this was run against a real account."""
from __future__ import annotations

import base64
import json
from decimal import Decimal
from typing import Optional

from ..adapters.base import (
    CatalogItem, SupplierError, SupplierOrderInfo, SupplierOrderRequest, SupplierOrderResult, SupplierProductInfo,
)
from . import affiliate_sources as AS
from .feedparse import parse_price


def _call(method: str, url: str, headers: dict, body: Optional[dict] = None, *, what: str) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    if data is not None:
        headers = {**headers, "Content-Type": "application/json"}
    from ..services import pod_limiter as LIM
    wait = LIM.cooling(url)
    if wait > 0:  # the supplier said "too many requests" a moment ago: do not call it again until the pause is over
        raise SupplierError(f"{what}: supplier ne abhi roka hai (rate limit), {int(wait)} second baad try hoga.", retryable=True, status_code=429)
    LIM.wait_turn(url)
    st, raw = AS.request(method, url, headers, data)
    LIM.note_status(url, st)
    if st in (401, 403):
        raise SupplierError(f"{what}: token galat ya permission nahi (HTTP {st}).", status_code=st)
    if st == 429 or st >= 500:
        raise SupplierError(f"{what}: abhi busy (HTTP {st}), baad mein try hoga.", retryable=True, status_code=st)
    if st >= 400:
        raise SupplierError(f"{what}: HTTP {st} {raw[:200].decode('utf-8', 'replace')}", status_code=st)
    try:
        return json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        raise SupplierError(f"{what}: jawab samajh nahi aaya.")


def _split_name(name: str) -> tuple[str, str]:
    parts = (name or "").strip().split(None, 1)
    return (parts[0] if parts else "-", parts[1] if len(parts) > 1 else "-")


def _join_title(product: str, variant: str) -> str:
    """'<product> - <variant>' but not when the variant name already starts with the product name (Printful: 'X - T-shirt / Tan / XS') - that doubled the title on the shop."""
    product, variant = (product or "").strip(), (variant or "").strip()
    if not variant or variant.lower().startswith(product.lower()):
        return (variant or product)[:250]
    return f"{product} - {variant}"[:250]


class PrintfulSupplier:
    name = "printful"
    supports_lookup = True
    BASE = "https://api.printful.com"

    def __init__(self, cfg: dict, sec: dict):
        self.h = {"Authorization": f"Bearer {sec.get('api_token', '')}", "User-Agent": "CheapeDeal/18"}
        self.store_id = str(cfg.get("store_id") or "").strip()
        if self.store_id:
            self.h["X-PF-Store-Id"] = self.store_id

    def _store(self) -> None:
        """Every `/store/...` or `/orders...` call needs to say which store it's for, once a Printful token covers
        more than one store - that's exactly the "This endpoint requires `store_id`!" HTTP 400 Printful sends back.
        If Store ID was already set on the Connect page, there's nothing to do. Otherwise, auto-detect it the same
        way PrintifySupplier._shop() already does for Printify's identical multi-shop case: call /stores (the one
        endpoint that works without a store id already picked) and use it automatically when there's only one -
        only ask for the Store ID by hand when the account genuinely has more than one to choose between.

        v24.26 fix: /stores itself is an ACCOUNT-level endpoint. Printful's own docs say X-PF-Store-Id is
        "required only for account level token", and most people generate a Private Token from inside one
        store's own Settings > API page - a STORE-level token, which already implies its one store and isn't
        allowed to list every store on the account. That normal, valid, single-store token was making every
        single Printful action (even just "Test") fail immediately with a flat "HTTP 400" from this /stores
        call, before ever reaching the real endpoint. A 401/403 here still means the token itself is bad and
        should keep failing loudly; anything else (400 and friends) just means "this token already knows its
        one store" - proceed without a store id, exactly as if none of this auto-detect ran at all."""
        if self.store_id:
            return
        try:
            d = _call("GET", self.BASE + "/stores", self.h, what="Printful stores")
        except SupplierError as e:
            if e.status_code in (401, 403):
                raise
            return
        stores = d.get("result") or []
        if len(stores) == 1:
            self.store_id = str(stores[0]["id"])
            self.h["X-PF-Store-Id"] = self.store_id
        elif len(stores) > 1:
            names = ", ".join(f"{s.get('name', '')} (id {s.get('id')})" for s in stores)
            raise SupplierError(f"Printful account mein {len(stores)} stores hain: {names}. Connect page par 'Store ID' field mein sahi wala ID daal do.")
        # zero stores: let the real call below fail with Printful's own message instead of guessing one

    def _get(self, path: str, what: str) -> dict:
        try:
            return _call("GET", self.BASE + path, self.h, what=what)
        except SupplierError as e:
            # v24.28: v24.26 stopped a bad /stores auto-detect call from masking everything behind a flat
            # "HTTP 400", but the REAL product/order call can still hit this exact Printful error on its own -
            # most often because the account has no Store at all yet (Printful requires one to be created in
            # the Dashboard, under Stores > "Connect via API", before any product/order endpoint works), not
            # because of anything this code got wrong. Turn Printful's raw JSON into an actionable next step
            # instead of leaving a cryptic "This endpoint requires `store_id`!" on screen.
            if e.status_code == 400 and "store_id" in str(e):
                if self.store_id:
                    raise SupplierError(
                        f"Printful ne Store ID '{self.store_id}' ko nahi maana. Printful Dashboard > Stores mein "
                        "jaake sahi Store ID check karo aur Connect page ke 'Store ID' field mein update karo.",
                        status_code=400) from e
                raise SupplierError(
                    "Printful ne store_id maanga, lekin koi store nahi mila. Matlab: Printful account mein abhi "
                    "tak koi Store nahi bana hai (ya ye token use dekh nahi pa raha). Fix: Printful Dashboard > "
                    "Stores > 'Connect via API' click karke pehle ek Store bana lo, phir dubara Test/Save karo. "
                    "Store pehle se bana ho to uska ID Connect page ke 'Store ID' field mein daal do.",
                    status_code=400) from e
            raise

    def test_connection(self) -> str:
        self._store()
        d = self._get("/store/products?limit=1", "Printful")
        total = (d.get("paging") or {}).get("total", len(d.get("result") or []))
        return f"Printful se connect ho gaya. Tumhare store mein {total} product hain."

    def list_catalog(self, query: str = "", page: int = 1, page_size: int = 20) -> list[CatalogItem]:
        self._store()
        d = self._get(f"/store/products?offset={max(0, (page - 1) * page_size)}&limit={min(100, page_size)}" + (f"&search={query}" if query else ""), "Printful products")
        out = []
        for sp in d.get("result") or []:
            det = self._get(f"/store/products/{sp['id']}", "Printful product").get("result") or {}
            for v in det.get("sync_variants") or []:
                if not v.get("id"):
                    continue
                cost = self.base_cost(v)
                out.append(CatalogItem(supplier_product_id=f"{sp['id']}:{v['id']}", vid=str(v["id"]), title=_join_title(sp.get('name', ''), v.get('name', '')),
                                       cost=cost, stock=999 if v.get("availability_status", "active") in ("active", "") else 0, sku=str(v.get("sku") or ""),
                                       image_url=str(sp.get("thumbnail_url") or ""), description="", category="Print on demand"))
        return out

    def base_cost(self, sync_variant: dict) -> Decimal:
        """What Printful charges US for this variant (the base price), never the retail price you set."""
        vid = (sync_variant.get("product") or {}).get("variant_id") or sync_variant.get("variant_id")
        if not vid:
            raise SupplierError("Printful: is variant ka catalog id nahi mila, cost padh nahi sakte. (jawab mein ye keys the: "
                                + ", ".join(sorted(str(k) for k in sync_variant)[:12]) + ")")
        d = self._get(f"/products/variant/{vid}", "Printful cost").get("result") or {}
        price = parse_price((d.get("variant") or {}).get("price"))
        if price is None:
            raise SupplierError("Printful: base cost nahi mila (koi andaaza nahi lagaya).")
        return price

    def get_product_info(self, vid: str) -> SupplierProductInfo:
        self._store()
        res = self._get(f"/store/variants/{vid}", "Printful variant").get("result") or {}
        sv = res.get("sync_variant") or res  # Printful wraps the variant in "sync_variant"; accept the flat shape too
        cost = self.base_cost(sv)
        return SupplierProductInfo(vid=str(vid), stock=999, price=cost)

    def publish_design(self, *, spec: dict, title: str, description: str, markup: Decimal, design_url: str, n_colors: int = 1, **_: object) -> str:
        """Create a sync product at Printful: find the catalog product by words, pick variants, upload by public design URL. Returns the sync product id."""
        from ..services import pod_publish as PP
        self._store()
        cat = (self._get("/products", "Printful catalog").get("result")) or []
        prod = PP.pick_title([c for c in cat if not c.get("is_discontinued")], spec, key=lambda c: f"{c.get('title', '')} {c.get('type_name', '')}")
        if not prod:
            raise SupplierError(f"Printful catalog mein '{spec['label']}' nahi mila.")
        det = (self._get(f"/products/{prod['id']}", "Printful product").get("result")) or {}
        vs = [v for v in det.get("variants") or [] if v.get("in_stock", True) and parse_price(v.get("price")) is not None]
        pick = PP.pick_variants(vs, spec, n_colors=n_colors)
        if not pick:
            raise SupplierError(f"Printful '{prod.get('title')}' ke variants stock mein nahi.")
        body = {"sync_product": {"name": title, "thumbnail": design_url},
                "sync_variants": [{"variant_id": v["id"], "retail_price": str(PP.retail_price(parse_price(v["price"]), markup)), "files": [{"url": design_url}]} for v in pick]}
        r = (_call("POST", self.BASE + "/store/products", self.h, body, what="Printful create product").get("result")) or {}
        if not r.get("id"):
            raise SupplierError("Printful ne product ka id nahi diya.")
        return str(r["id"])

    def create_order(self, req: SupplierOrderRequest) -> SupplierOrderResult:
        self._store()
        body = {"external_id": req.order_number, "shipping": "STANDARD",
                "recipient": {"name": req.customer_name, "address1": req.address1, "address2": req.address2, "city": req.city, "state_code": req.province,
                              "country_code": req.country_code, "zip": req.zip_code, "phone": req.phone, "email": req.email},
                "items": [{"sync_variant_id": int(ln.vid), "quantity": ln.quantity} for ln in req.lines]}
        d = _call("POST", self.BASE + "/orders?confirm=true", self.h, body, what="Printful order")
        r = d.get("result") or {}
        if not r.get("id"):
            raise SupplierError("Printful ne order ka id nahi diya.", ambiguous=True)
        return SupplierOrderResult(supplier_order_id=str(r["id"]), status=str(r.get("status", "")), raw=r)

    def find_order(self, order_number: str) -> Optional[SupplierOrderResult]:
        self._store()
        try:
            r = self._get(f"/orders/@{order_number}", "Printful order").get("result") or {}
        except SupplierError as e:
            if e.status_code == 404:
                return None
            raise
        return SupplierOrderResult(supplier_order_id=str(r["id"]), status=str(r.get("status", "")), raw=r) if r.get("id") else None

    def get_order_info(self, supplier_order_id: str) -> SupplierOrderInfo:
        self._store()
        r = self._get(f"/orders/{supplier_order_id}", "Printful order").get("result") or {}
        raw = str(r.get("status", ""))
        status = {"draft": "pending", "pending": "pending", "inprocess": "confirmed", "onhold": "confirmed", "partial": "confirmed", "fulfilled": "shipped",
                  "canceled": "cancelled", "failed": "cancelled"}.get(raw, "pending")
        sh = (r.get("shipments") or [{}])[0]
        return SupplierOrderInfo(supplier_order_id=str(supplier_order_id), status=status, raw_status=raw, tracking_number=str(sh.get("tracking_number") or ""),
                                 carrier=str(sh.get("carrier") or sh.get("service") or ""), raw=r)


class PrintifySupplier:
    name = "printify"
    supports_lookup = False
    BASE = "https://api.printify.com/v1"

    def __init__(self, cfg: dict, sec: dict):
        self.h = {"Authorization": f"Bearer {sec.get('api_token', '')}", "User-Agent": "CheapeDeal/18"}  # Printify requires a User-Agent
        self.shop = str(cfg.get("shop_id") or "").strip()
        self.provider_id = str(cfg.get("print_provider_id") or "").strip()

    def _shop(self) -> str:
        if self.shop:
            return self.shop
        shops = _call("GET", self.BASE + "/shops.json", self.h, what="Printify shops")
        shops = shops if isinstance(shops, list) else shops.get("data", [])
        if len(shops) != 1:
            raise SupplierError(f"Printify account mein {len(shops)} shops hain: connection mein Shop ID daalo.")
        self.shop = str(shops[0]["id"])
        return self.shop

    def test_connection(self) -> str:
        d = _call("GET", self.BASE + f"/shops/{self._shop()}/products.json?limit=1", self.h, what="Printify")
        return f"Printify se connect ho gaya (shop {self.shop}), {d.get('total', len(d.get('data') or []))} product hain."

    def list_catalog(self, query: str = "", page: int = 1, page_size: int = 20) -> list[CatalogItem]:
        d = _call("GET", self.BASE + f"/shops/{self._shop()}/products.json?page={max(1, page)}&limit={min(50, page_size)}", self.h, what="Printify products")
        out = []
        q = (query or "").lower()
        for p in d.get("data") or []:
            if q and q not in str(p.get("title", "")).lower():
                continue
            img = next((i.get("src") for i in p.get("images") or [] if i.get("is_default")), "") or ((p.get("images") or [{}])[0].get("src", ""))
            for v in p.get("variants") or []:
                if not v.get("is_enabled", True) or v.get("cost") is None:
                    continue
                out.append(CatalogItem(supplier_product_id=f"{p['id']}:{v['id']}", vid=f"{p['id']}:{v['id']}", title=_join_title(p.get('title', ''), v.get('title', '')),
                                       cost=(Decimal(str(v["cost"])) / 100).quantize(Decimal("0.01")), stock=999 if v.get("is_available", True) else 0,
                                       sku=str(v.get("sku") or ""), image_url=str(img or ""), description=str(p.get("description") or "")[:600], category="Print on demand"))
        return out

    def get_product_info(self, vid: str) -> SupplierProductInfo:
        pid, _, vnum = str(vid).partition(":")
        p = _call("GET", self.BASE + f"/shops/{self._shop()}/products/{pid}.json", self.h, what="Printify product")
        for v in p.get("variants") or []:
            if str(v.get("id")) == vnum and v.get("cost") is not None:
                return SupplierProductInfo(vid=vid, stock=999 if v.get("is_available", True) and v.get("is_enabled", True) else 0, price=(Decimal(str(v["cost"])) / 100).quantize(Decimal("0.01")))
        raise SupplierError("Printify: ye variant ab nahi mila.")

    def publish_design(self, *, spec: dict, title: str, description: str, png: bytes, fixed_price: Decimal, n_colors: int = 1, **_: object) -> str:
        """Create a product in the Printify shop: blueprint by words, first print provider (or cfg print_provider_id), upload the PNG (base64), variants of one colour."""
        from ..services import pod_publish as PP
        bps = _call("GET", self.BASE + "/catalog/blueprints.json", self.h, what="Printify catalog")
        bps = bps if isinstance(bps, list) else bps.get("data", [])
        bp = PP.pick_title(bps, spec, key=lambda b: b.get("title", ""))
        if not bp:
            raise SupplierError(f"Printify catalog mein '{spec['label']}' nahi mila.")
        provs = _call("GET", self.BASE + f"/catalog/blueprints/{bp['id']}/print_providers.json", self.h, what="Printify providers")
        provs = provs if isinstance(provs, list) else provs.get("data", [])
        if not provs:
            raise SupplierError("Printify: is product ka koi print provider nahi.")
        prov = next((p for p in provs if str(p.get("id")) == self.provider_id), provs[0])
        vd = _call("GET", self.BASE + f"/catalog/blueprints/{bp['id']}/print_providers/{prov['id']}/variants.json", self.h, what="Printify variants")
        vs = vd.get("variants") if isinstance(vd, dict) else vd
        pick = PP.pick_variants(vs or [], spec, color_of=lambda v: str((v.get("options") or {}).get("color") or ""), n_colors=n_colors)
        if not pick:
            raise SupplierError("Printify: is provider ke paas variants nahi mile.")
        ph = pick[0].get("placeholders") or [{}]
        pos = "front" if any(x.get("position") == "front" for x in ph) else (ph[0].get("position") or "front")
        up = _call("POST", self.BASE + "/uploads/images.json", self.h, {"file_name": f"{title[:40]}.png", "contents": base64.b64encode(png).decode()}, what="Printify upload")
        if not up.get("id"):
            raise SupplierError("Printify ne design upload ka id nahi diya.")
        ids = [v["id"] for v in pick]
        body = {"title": title, "description": description, "blueprint_id": bp["id"], "print_provider_id": prov["id"],
                "variants": [{"id": i, "price": int(fixed_price * 100), "is_enabled": True} for i in ids],
                "print_areas": [{"variant_ids": ids, "placeholders": [{"position": pos, "images": [{"id": up["id"], "x": 0.5, "y": 0.5, "scale": 1, "angle": 0}]}]}]}
        r = _call("POST", self.BASE + f"/shops/{self._shop()}/products.json", self.h, body, what="Printify create product")
        if not r.get("id"):
            raise SupplierError("Printify ne product ka id nahi diya.")
        return str(r["id"])

    def create_order(self, req: SupplierOrderRequest) -> SupplierOrderResult:
        first, last = _split_name(req.customer_name)
        items = []
        for ln in req.lines:
            pid, _, vnum = str(ln.vid).partition(":")
            if not vnum.isdigit():
                raise SupplierError(f"Printify: variant id '{ln.vid}' galat hai (product:variant chahiye).")
            items.append({"product_id": pid, "variant_id": int(vnum), "quantity": ln.quantity})
        body = {"external_id": req.order_number, "label": req.order_number, "line_items": items, "shipping_method": 1, "send_shipping_notification": False,
                "address_to": {"first_name": first, "last_name": last, "email": req.email, "phone": req.phone, "country": req.country_code, "region": req.province,
                               "address1": req.address1, "address2": req.address2, "city": req.city, "zip": req.zip_code}}
        d = _call("POST", self.BASE + f"/shops/{self._shop()}/orders.json", self.h, body, what="Printify order")
        if not d.get("id"):
            raise SupplierError("Printify ne order ka id nahi diya.", ambiguous=True)
        try:  # an order made through the API still has to be sent to production
            _call("POST", self.BASE + f"/shops/{self._shop()}/orders/{d['id']}/send_to_production.json", self.h, {}, what="Printify production")
        except SupplierError as e:
            if e.retryable:
                raise SupplierError(f"Printify order {d['id']} ban gaya par production par nahi gaya: {e}", ambiguous=True)
        return SupplierOrderResult(supplier_order_id=str(d["id"]), status=str(d.get("status", "")), raw=d)

    def find_order(self, order_number: str) -> Optional[SupplierOrderResult]:
        return None

    def get_order_info(self, supplier_order_id: str) -> SupplierOrderInfo:
        d = _call("GET", self.BASE + f"/shops/{self._shop()}/orders/{supplier_order_id}.json", self.h, what="Printify order")
        raw = str(d.get("status", ""))
        status = {"pending": "pending", "on-hold": "pending", "sending-to-production": "confirmed", "in-production": "confirmed", "partially-fulfilled": "confirmed",
                  "fulfilled": "shipped", "canceled": "cancelled", "has-issues": "pending"}.get(raw, "pending")
        sh = (d.get("shipments") or [{}])[0]
        if sh.get("delivered_at"):
            status = "delivered"
        return SupplierOrderInfo(supplier_order_id=str(supplier_order_id), status=status, raw_status=raw, tracking_number=str(sh.get("number") or ""),
                                 carrier=str(sh.get("carrier") or ""), raw=d)
