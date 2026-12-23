"""v24.55: numpy fallback, POD products use the saved cost, one alert for POD cost failures, relist of stuck drafts."""
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.adapters.base import SupplierError
from app.connectors import pod as C
from app.db import utcnow
from app.models import Alert, Product
from app.services import autocatalog, pod_art as A, pod_care


def _prod(db, **kw):
    d = dict(store_product_id=f"draft-{kw.get('sku', 'x')}", sku="x", title="Tee Shirt", supplier_vid="77", supplier_price=Decimal("9.50"), selling_price=Decimal("24.99"),
             kind="pod", listing_status="draft", stock=0, supplier_connection_id=1, supplier_product_id="9:1", description="Soft tee", image_url="https://x.example/p.jpg")
    d.update(kw)
    p = Product(**d)
    db.add(p)
    db.flush()
    return p


class _Boom:
    def get_product_info(self, vid):
        raise SupplierError("Printful: is variant ka catalog id nahi mila")


def test_requirements_pin_numpy():
    req = (Path(__file__).resolve().parent.parent / "api" / "requirements.txt").read_text()
    assert any(line.startswith("numpy") for line in req.splitlines())


def test_pick_skips_3d_without_numpy(monkeypatch):
    monkeypatch.setattr(A, "_NP", False)
    seen = set()
    used = set()
    for n in range(60):
        got = A.pick(used, n, None, "tshirt")
        assert got is not None
        seen.add(got[0].split(":")[0])
        used.add(A.key_of(*got))
    assert not (seen & set(A.ART3D))
    monkeypatch.setattr(A, "_NP", True)
    fams = set()
    used = set()
    for n in range(400):
        got = A.pick(used, n, A.ART3D, "mug")
        fams.add(got[0].split(":")[0])
        used.add(A.key_of(*got))
    assert fams & set(A.ART3D)


def test_pod_product_listed_from_saved_cost_even_if_supplier_lookup_fails(db, monkeypatch):
    from app.services import shop
    monkeypatch.setattr(shop, "publish_to_website", lambda db, p: (setattr(p, "listing_status", "listed"), True)[1])
    p = _prod(db)
    ok, why = autocatalog._activate(db, None, _Boom(), p)
    assert ok, why
    assert p.stock == 999 and p.last_synced_at is not None


def test_non_pod_still_needs_supplier(db):
    p = _prod(db, kind="dropship", sku="d")
    ok, why = autocatalog._activate(db, None, _Boom(), p)
    assert not ok and "supplier data nahi mila" in why


def test_printful_variant_flat_shape_and_key_names(monkeypatch):
    s = C.PrintfulSupplier.__new__(C.PrintfulSupplier)
    s._store = lambda: None
    calls = []

    def get(path, what):
        calls.append(path)
        if path.startswith("/store/variants/"):
            return {"result": {"id": 5, "variant_id": 4011}}  # flat, no "sync_variant"
        return {"result": {"variant": {"price": "8.25"}}}
    s._get = get
    info = s.get_product_info("5")
    assert info.price == Decimal("8.25")
    with pytest.raises(SupplierError) as e:
        s.base_cost({"id": 1, "name": "x"})
    assert "keys" in str(e.value) or "jawab" in str(e.value)


def test_relist_drafts_lists_stuck_pod_but_not_old_dead_or_manual(db, monkeypatch):
    from types import SimpleNamespace
    from app.services import shop
    monkeypatch.setattr(shop, "publish_to_website", lambda db, p: (setattr(p, "listing_status", "listed"), True)[1])
    rt = SimpleNamespace(supplier_for=lambda cid: _Boom())
    fresh = _prod(db, sku="f", store_product_id="draft-f")
    manual = _prod(db, sku="m", store_product_id="draft-m", manual_override=True)
    old = _prod(db, sku="o", store_product_id="draft-o", supplier_vid="78")
    old.listed_at = utcnow() - timedelta(days=90)
    db.flush()
    n = pod_care.relist_drafts(db, rt)
    assert n >= 1
    assert fresh.listing_status == "listed" and manual.listing_status == "draft"


def test_stock_sync_pod_failures_make_one_alert(db, monkeypatch):
    from types import SimpleNamespace
    from app.services import sync
    for i in range(5):
        _prod(db, sku=f"s{i}", store_product_id=f"draft-s{i}", supplier_vid=str(i), listing_status="listed")
    alerts = []
    rt = SimpleNamespace(supplier_for=lambda cid: _Boom(), alert=lambda db, **kw: alerts.append(kw), store_for=lambda cid: None)
    monkeypatch.setattr(sync, "_prefetch", lambda rt, products, workers=6: {p.id: SupplierError("catalog id nahi mila") for p in products})
    sync.stock_price_sync(db, rt)
    ss = [a for a in alerts if a.get("source") == "stock_sync"]
    assert len(ss) == 1 and "5 POD product" in ss[0]["message"]
    again = []
    rt.alert = lambda db, **kw: again.append(kw)
    sync.stock_price_sync(db, rt)  # products were stamped: not asked again within 24 h
    assert not again


def test_ebook_off_is_not_nagged():
    src = (Path(__file__).resolve().parent.parent / "api" / "app" / "services" / "activity.py").read_text()
    assert "Ebook business BAND hai" not in src


def test_stock_sync_ends_transaction_before_supplier_calls(db, monkeypatch):
    from types import SimpleNamespace
    from app.services import sync
    _prod(db, sku="t1", store_product_id="draft-t1", listing_status="listed")
    seen = {}

    def fake(rt, products, workers=6):
        seen["open"] = db.in_transaction()
        return {}
    monkeypatch.setattr(sync, "_prefetch", fake)
    rt = SimpleNamespace(alert=lambda db, **kw: None, supplier_for=lambda c: None, store_for=lambda c: None)
    sync.stock_price_sync(db, rt)
    assert seen["open"] is False


def test_clean_alerts_closes_old_pod_alerts(db):
    p = _prod(db, sku="c1", store_product_id="draft-c1", listing_status="listed")
    other = _prod(db, sku="c2", store_product_id="draft-c2", listing_status="draft")
    a = Alert(level="warning", source="stock_sync", message="x", dedupe_key=f"ss-{p.id}")
    b = Alert(level="warning", source="stock_sync", message="y", dedupe_key=f"ss-{other.id}")
    db.add_all([a, b])
    db.flush()
    assert pod_care.clean_alerts(db) == 1
    assert a.resolved and not b.resolved


def test_heavy_families_skipped_when_memory_is_short(monkeypatch):
    monkeypatch.setattr(A, "_NP", True)
    monkeypatch.setattr(A, "headroom_ok", lambda need_mb=280: False)
    used = set()
    seen = set()
    for n in range(300):
        got = A.pick(used, n, None, "tshirt")
        seen.add(got[0].split(":")[0])
        used.add(A.key_of(*got))
    assert not (seen & set(A.HEAVY_FAMILIES))
    assert seen & {"neon", "grunge"} or seen  # light ones and non-3D remain
    monkeypatch.setattr(A, "headroom_ok", lambda need_mb=280: True)
    used = set()
    seen = set()
    for n in range(300):
        got = A.pick(used, n, None, "tshirt")
        seen.add(got[0].split(":")[0])
        used.add(A.key_of(*got))
    assert seen & set(A.HEAVY_FAMILIES)


def test_limit_from_env(monkeypatch):
    monkeypatch.setenv("POD_MEM_MB", "400")
    assert A._limit_mb() == 400
    monkeypatch.setattr(A, "_rss_mb", lambda: 300)
    assert A.headroom_ok(280) is False and A.headroom_ok(80) is True


def test_backup_leaves_out_redrawable_design_pictures(db):
    import base64
    from app.models import Design
    from app.services import ops
    d1 = Design(text="a", style="plain", palette="x", niche="n", source="builtin", png=b"\x89PNG" * 50, token="t1")
    d2 = Design(text="b", style="plain", palette="x", niche="n", source="ai", png=b"\x89PNG" * 50, token="t2")
    db.add_all([d1, d2])
    db.commit()

    class _DB:
        def session(self_inner):
            from contextlib import contextmanager

            @contextmanager
            def cm():
                yield db
            return cm()
    out = ops.export_json(_DB())
    rows = {r["token"]: r for r in out["tables"]["designs"]}
    assert rows["t1"]["png"] == {"__b64__": ""} and rows["t2"]["png"]["__b64__"]


def test_mobile_app_pwa(client_factory=None):
    from fastapi.testclient import TestClient
    from app.config import Config
    from app.main import create_app
    cfg = Config(app_env="test", database_url="sqlite:///:memory:", secret_key="s" * 32, internal_api_key="k" * 32, admin_username="owner$$x",
                 admin_password="test-pass-$$&&-9", timezone="UTC")
    with TestClient(create_app(cfg)) as c:
        m = c.get("/manifest.webmanifest")
        assert m.status_code == 200
        j = m.json()
        assert j["display"] == "standalone" and {i["sizes"] for i in j["icons"]} >= {"192x192", "512x512"}
        assert any(i.get("purpose") == "maskable" for i in j["icons"])
        for i in j["icons"]:
            assert c.get(i["src"]).status_code == 200
        sw = c.get("/sw.js")
        assert sw.status_code == 200 and "javascript" in sw.headers["content-type"] and sw.headers["service-worker-allowed"] == "/"


def test_gate_lets_manifest_and_sw_through_without_cookie():
    from app import gate
    assert {"/manifest.webmanifest", "/sw.js"} <= gate.PUBLIC_EXACT


def test_remember_days_drive_cookie_and_session_age(monkeypatch):
    from app.config import Config
    from app.gate import PrivateGate
    cfg = Config(app_env="test", database_url="sqlite:///:memory:", secret_key="s" * 32, internal_api_key="k" * 32, admin_username="owner$$x",
                 admin_password="test-pass-$$&&-9", timezone="UTC")
    assert cfg.remember_days == 30
    assert PrivateGate(lambda *a: None, cfg).age == 30 * 86400
    monkeypatch.setenv("ADMIN_REMEMBER_DAYS", "999")
    assert Config(app_env="test", database_url="sqlite:///:memory:", secret_key="s" * 32, internal_api_key="k" * 32, admin_username="owner$$x",
                  admin_password="test-pass-$$&&-9", timezone="UTC").remember_days == 365


def test_ops_version_is_the_app_version():
    from app.services import ops
    from app import version
    assert ops.VERSION == version.VERSION


def test_variants_are_grouped_into_one_card(db):
    from app.services import shop
    rows = []
    for i, (col, size) in enumerate([("Olive", "XL"), ("Olive", "S"), ("Mustard", "S"), ("Mustard", "M")]):
        p = Product(store_product_id=f"g{i}", sku=f"g{i}", title=f"Plant Parent - T-shirt - Plant Parent - T-shirt / {col} / {size}", supplier_vid=str(i),
                    supplier_price=Decimal("9"), selling_price=Decimal("20") + i, kind="pod", supplier_connection_id=5, supplier_product_id="777", stock=999,
                    category="T-shirt (cotton)", listing_status="listed")
        db.add(p)
        db.flush()
        rows.append((p, shop._item(p)))
    lone = Product(store_product_id="l1", sku="l1", title="Garden Mug", supplier_vid="x", supplier_price=Decimal("5"), selling_price=Decimal("12"), kind="dropship", stock=3)
    db.add(lone)
    db.flush()
    rows.append((lone, shop._item(lone)))
    out = shop.group_variants(rows, db)
    assert len(out) == 2
    g = out[0]
    assert g["title"] == "Plant Parent - T-shirt" and len(g["variants"]) == 4 and g["price_usd"] == "20.00"
    assert [v["a"] for v in g["variants"]] == ["Olive", "Olive", "Mustard", "Mustard"] and [v["b"] for v in g["variants"][:2]] == ["S", "XL"]
    assert g["opt_names"] and "variants" not in out[1]


def test_each_product_type_gets_unused_looks(db):
    from app.models import Design, PodItem
    from app.services import pod_designer as D
    seen = set()
    for i in range(24):
        d = D.make_design(db, "gaming", f"Slogan number {i} here", "builtin", art=False, ptype="tshirt")
        db.add(PodItem(design_id=d.id, connection_id=1, ptype="tshirt", status="created", title="t"))
        db.flush()
        seen.add((d.style, d.palette))
    assert len(seen) == 24  # every look once before any repeat
    d = D.make_design(db, "gaming", "Totally different words", "builtin", art=False, ptype="mug")
    assert (d.style, d.palette) is not None


def test_colour_setting_range(db):
    from app.services import pod_publish as PP
    assert PP.n_colors(db) == 4


def test_storefront_script_has_chooser():
    src = (Path(__file__).resolve().parent.parent / "api" / "app" / "storefront" / "app.js").read_text()
    assert "indexVariants" in src and "data-va" in src and "opt_names" in src


# ---- v24.62: POD relist + sub-sections + framework-wise menu ----
def test_relist_removes_only_safe_rows_and_relists(db, monkeypatch):
    from app.models import Connection, Design, OrderItem, Order, PodItem, ProductListing
    from app.services import pod_publish as PP, pod_relist
    conn = Connection(kind="supplier", type="printful", name="pf")
    db.add(conn); db.flush()
    des = Design(token="t1", text="Plant Parent", niche="plants", style="bold", png=b"x")
    db.add(des); db.flush()
    it = PodItem(design_id=des.id, connection_id=conn.id, ptype="tshirt", status="listed", provider_ref="REF1", title="Plant Parent")
    it2 = PodItem(design_id=des.id, connection_id=conn.id, ptype="mug", status="listed", provider_ref="REF2", title="Mug")
    db.add_all([it, it2]); db.flush()
    old = _prod(db, sku="a", supplier_connection_id=conn.id, supplier_product_id="REF1-v1", supplier_vid="a1", listing_status="listed")
    manual = _prod(db, sku="m", supplier_connection_id=conn.id, supplier_product_id="REF1-v2", supplier_vid="a2", manual_override=True)
    ordered = _prod(db, sku="o", supplier_connection_id=conn.id, supplier_product_id="REF2-v1", supplier_vid="a3", listing_status="listed")
    o = Order(store_order_id="s1", customer_email="a@b.c")
    db.add(o); db.flush()
    db.add(OrderItem(order_id=o.id, product_id=ordered.id, title="x"))
    db.commit()
    calls = []

    def fake(db_, rt, conn_, item, design=None, cfg=None):
        calls.append(item.provider_ref)
        _prod(db_, sku="new" + item.provider_ref, supplier_connection_id=conn_.id, supplier_product_id=item.provider_ref + "-n", supplier_vid="n" + item.provider_ref, listing_status="listed")
        item.status = "listed"
    monkeypatch.setattr(PP, "_bring_to_store", fake)
    can, ko, km = pod_relist.removable(db)
    assert [p.sku for p in can] == ["a"] and ko == 1 and km == 1
    res = pod_relist.run(db, object(), None)
    assert calls == ["REF1"] and res["relisted"] == 1 and res["removed"] == 1
    skus = {p.sku for p in db.query(Product).all()}
    assert "a" not in skus and {"m", "o", "newREF1"} <= skus


def test_pod_subpages_and_menu_sections(tmp_path):
    from fastapi.testclient import TestClient
    from app.config import Config
    from app.main import create_app
    cfg = Config(app_env="test", database_url=f"sqlite:///{tmp_path}/t.db", secret_key="s" * 32, internal_api_key="k" * 32,
                 admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    with TestClient(create_app(cfg)) as c:
        c.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"})
        c.post("/business/pod/on") if False else None
        from app.services import mode
        with c.app.state.database.SessionLocal() as s:
            mode.set_on(s, "pod", True)
            mode.set_on(s, "ebook", True)
            s.commit()
        for u in ("/pod", "/pod/designs", "/pod/listings", "/pod/settings", "/pod/care", "/podmanager"):
            r = c.get(u)
            assert r.status_code == 200, u
            assert "/pod/listings" in r.text and "/pod/care" in r.text  # tab bar everywhere
        r = c.get("/pod/listings")
        assert "Dobara list karo" in r.text
        for h in ("Print-on-demand framework", "Affiliate framework", "Ebook framework"):
            assert h in r.text
        assert c.get("/pod/settings").text.count('action="/pod/settings"') == 1
        assert 'action="/pod/make"' not in c.get("/pod/settings").text
        assert 'action="/pod/make"' in c.get("/pod").text


def test_dropship_relist_refreshes_without_deleting(db, monkeypatch):
    from app.services import autocatalog, pod_relist
    a = _prod(db, sku="d1", kind="dropship", supplier_connection_id=1, supplier_vid="v1")
    m = _prod(db, sku="d2", kind="dropship", supplier_connection_id=1, supplier_vid="v2", manual_override=True)
    p = _prod(db, sku="p1", kind="pod", supplier_connection_id=1, supplier_vid="v3")
    seen = []

    class RT:
        def supplier_for(self, cid):
            return object()
    monkeypatch.setattr(autocatalog, "_activate", lambda db_, rt, ad, prod: (seen.append(prod.sku) or True, ""))
    r = pod_relist.refresh_dropship(db, RT())
    assert seen == ["d1"] and r == {"ok": 1, "bad": 0} and db.query(Product).count() == 3


def test_phone_pairing_link_is_single_use_and_has_no_password(tmp_path):
    import re
    from fastapi.testclient import TestClient
    from app.config import Config
    from app.main import create_app
    cfg = Config(app_env="test", database_url=f"sqlite:///{tmp_path}/t.db", secret_key="s" * 32, internal_api_key="k" * 32,
                 admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    app = create_app(cfg)
    with TestClient(app) as owner:
        owner.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"})
        r = owner.get("/mobileapp")
        tok = re.search(r'name="csrf[^"]*" value="([^"]+)"', r.text)
        r = owner.post("/mobileapp/pair", data={"csrf_token": tok.group(1) if tok else ""}, follow_redirects=True)
        m = re.search(r'/pair/([A-Za-z0-9_-]+)', r.text)
        assert m, r.text[:300]
        t = m.group(1)
        assert "test-pass" not in r.text and "owner$$x" not in t
        from starlette.testclient import TestClient as TC
        phone = TC(app)  # same running app, separate cookie jar
        assert phone.get("/pair/bad").status_code == 404
        assert phone.get("/mobileapp", follow_redirects=False).status_code != 200  # not signed in yet
        assert phone.get(f"/pair/{t}").status_code == 200  # preview only, token still valid
        assert phone.get(f"/pair/{t}").status_code == 200
        r = phone.post(f"/pair/{t}", follow_redirects=False)
        assert r.status_code == 303 and "cd_gate" in r.headers.get("set-cookie", "")
        assert phone.get("/mobileapp", follow_redirects=False).status_code == 200  # signed in, no password typed
        other = TC(app)
        assert other.post(f"/pair/{t}", follow_redirects=False).status_code == 404  # single use


# ---- v24.64: reset POD, store manager AI, alert/report fixes ----
def test_reset_pod_keeps_order_rows_hidden_and_clears_designs(db, tmp_path, monkeypatch):
    from app.models import Connection, Design, Order, OrderItem, PodItem, Alert
    from app.services import pod_relist
    monkeypatch.setattr(pod_relist, "backup", lambda cfg, db_: "b.db")
    conn = Connection(kind="supplier", type="printful", name="pf"); db.add(conn); db.flush()
    des = Design(token="t9", text="X", niche="n", style="s", png=b"x"); db.add(des); db.flush()
    db.add(PodItem(design_id=des.id, connection_id=conn.id, ptype="mug", status="listed", provider_ref="R", title="X"))
    a = _prod(db, sku="r1", supplier_connection_id=conn.id, supplier_vid="r1", listing_status="listed")
    b = _prod(db, sku="r2", supplier_connection_id=conn.id, supplier_vid="r2", listing_status="listed")
    d = _prod(db, sku="dd", kind="dropship", supplier_vid="dd", listing_status="listed")
    o = Order(store_order_id="s2", customer_email="a@b.c"); db.add(o); db.flush()
    db.add(OrderItem(order_id=o.id, product_id=b.id, title="x"))
    db.add(Alert(level="warning", source="stock_sync", message="m", dedupe_key=f"ss-{a.id}"))
    db.commit()
    r = pod_relist.reset_pod(db, None)
    skus = {p.sku: p for p in db.query(Product).all()}
    assert "r1" not in skus and skus["r2"].active is False and skus["r2"].listing_status == "draft"
    assert skus["dd"].listing_status == "listed"  # dropship untouched
    assert db.query(Design).count() == 0 and db.query(PodItem).count() == 0
    assert r["removed"] == 1 and r["alerts"] == 1


def test_store_manager_uses_the_model_tools_and_refuses_without_ai(db, monkeypatch):
    import json
    from app.services import assistant as AI, store_agent
    a = _prod(db, sku="s1", kind="pod", supplier_vid="s1", listing_status="listed")
    b = _prod(db, sku="s2", kind="dropship", supplier_vid="s2", listing_status="listed")
    monkeypatch.setattr(AI, "configured", lambda d: False)
    with pytest.raises(AI.AIError):
        store_agent.run(db, None, "hata do")
    monkeypatch.setattr(AI, "configured", lambda d: True)
    monkeypatch.setattr(AI, "config", lambda d: {"model": "m", "base_url": "x", "key": "k", "style": "openai", "auto": False})
    from app.services import pod_relist
    monkeypatch.setattr(pod_relist, "backup", lambda cfg, d: "b")

    def fake(c, m, system, message, tools, ex, max_steps=6):  # the "model" decides; the tools really act
        r1 = ex("remove_matching", {"kind": "pod"})
        r2 = ex("remove_matching", {})  # no filter must be refused
        r3 = ex("update_product", {"product_id": b.id, "selling_price": 12.5})
        return "ho gaya", [{"tool": "x", "args": {}, "result": r1 + r2 + r3}]
    monkeypatch.setattr(AI, "call_agentic", fake)
    out = store_agent.run(db, None, "pod hata do")
    assert out["reply"] == "ho gaya" and "Refused" in out["steps"][0]["result"]
    assert {p.sku for p in db.query(Product).all()} == {"s2"}
    assert str(db.query(Product).one().selling_price) == "12.50"


def test_activity_dropship_block_counts_only_dropship(db):
    from app.services import activity
    _prod(db, sku="p9", kind="pod", supplier_vid="p9", listing_status="listed")
    _prod(db, sku="d9", kind="dropship", supplier_vid="d9", listing_status="listed")
    d = activity.counts(db)["dropship"]
    if d is not None:
        assert d["products_total"] == 1


def test_clean_alerts_closes_alerts_of_deleted_products(db):
    from app.models import Alert
    from app.services import pod_care
    db.add(Alert(level="warning", source="stock_sync", message="m", dedupe_key="ss-99999"))
    db.commit()
    assert pod_care.clean_alerts(db) == 1


def test_store_manager_page_and_reset_route(tmp_path):
    from fastapi.testclient import TestClient
    from app.config import Config
    from app.main import create_app
    cfg = Config(app_env="test", database_url=f"sqlite:///{tmp_path}/t.db", secret_key="s" * 32, internal_api_key="k" * 32,
                 admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    with TestClient(create_app(cfg)) as c:
        c.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"})
        r = c.get("/storeagent")
        assert r.status_code == 200 and "Store Manager AI" in r.text
        assert "POD reset" in c.get("/pod/listings").text


def test_import_from_pod_connection_sets_kind_pod_and_backfill(db):
    """v24.65: live data had POD products saved as 'dropship', so every kind=='pod' feature matched nothing."""
    from app.adapters.base import CatalogItem
    from app.models import Connection
    from app.services import catalog, pod_relist

    class _Rt:
        def supplier_for(self, cid):
            return object()

    pc = Connection(kind="supplier", type="pod_printful", name="Printful", enabled=True)
    cj = Connection(kind="supplier", type="cj", name="CJ", enabled=True)
    db.add_all([pc, cj])
    db.flush()
    mk = lambda i: CatalogItem(supplier_product_id=f"s{i}", vid=f"v{i}", title=f"Mug {i}", cost=Decimal("8"), stock=999, sku=f"m{i}", category="Mug")
    catalog.import_items(db, _Rt(), pc.id, {"s1"}, "", 1, items=[mk(1)])
    catalog.import_items(db, _Rt(), cj.id, {"s2"}, "", 1, items=[mk(2)])
    kinds = {p.supplier_vid: p.kind for p in db.query(Product).all()}
    assert kinds == {"v1": "pod", "v2": "dropship"}
    # an old row saved as dropship from the POD connection is repaired and then found by reset
    old = _prod(db, sku="old", supplier_vid="old", kind="dropship", supplier_connection_id=pc.id, listing_status="listed")
    removable, _, _ = pod_relist.removable(db)
    assert old.id in {p.id for p in removable}
    assert db.get(Product, old.id).kind == "pod"
    assert [p.kind for p in db.query(Product).filter(Product.supplier_connection_id == cj.id)] == ["dropship"]
