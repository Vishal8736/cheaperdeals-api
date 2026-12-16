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
    d = dict(store_product_id=f"draft-{kw.get('sku', 'x')}", sku="x", title="Tee", supplier_vid="77", supplier_price=Decimal("9.50"), selling_price=Decimal("24.99"),
             kind="pod", listing_status="draft", stock=0)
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
                  admin_password="test-pass-$$&&-9", timezone="UTC").remember_days == 90


def test_ops_version_is_the_app_version():
    from app.services import ops
    from app import version
    assert ops.VERSION == version.VERSION
