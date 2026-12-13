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
