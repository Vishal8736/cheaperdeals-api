"""v24.53: the POD Manager agent."""
from decimal import Decimal

from app.models import Order, OrderItem, PodItem, PriceHistory, Product
from app.scheduler import SCHEDULE
from app.services import agents, pod_manager as M, pod_publish as PP
from app.services import settings_service as S
from app.services.job_runner import JOB_AGENT, run_job


def _p(db, sku, ptype, price, cost, **kw):
    p = Product(store_product_id=sku, sku=sku, title=sku, selling_price=Decimal(price), supplier_price=Decimal(cost), stock=50, kind="pod",
                category=PP.PRODUCT_TYPES[ptype]["label"], listing_status="listed", active=True, **kw)
    db.add(p)
    db.flush()
    return p


def test_agent_is_registered_everywhere():
    assert "pod_manager_run" in SCHEDULE and JOB_AGENT["pod_manager_run"] == "podmgr" and "podmgr" in agents.AGENTS


def test_flags_loss_low_and_ok(db):
    S.set_value(db, "min_margin_pct", "25")
    ok, low, loss = _p(db, "a", "mug", "20", "8"), _p(db, "b", "mug", "10", "8"), _p(db, "c", "tshirt", "9", "12")
    db.commit()
    a = M.audit(db)
    flags = {r["title"]: r["flag"] for r in a["rows"]}
    assert flags == {"a": "ok", "b": "low", "c": "loss"}
    assert any("ghate" in t for t in a["advice"])


def test_autofix_only_raises_and_respects_hand_prices(db):
    S.set_value(db, "min_margin_pct", "25")
    low = _p(db, "low", "mug", "10", "8")
    hand = _p(db, "hand", "mug", "10", "8", manual_override=True)
    big = _p(db, "big", "tshirt", "9", "30")  # would need far more than +50%
    nocost = _p(db, "nc", "mug", "10", "0")
    ok = _p(db, "ok", "mug", "30", "8")
    db.commit()
    res = M.run(db)
    db.commit()
    db.refresh(low), db.refresh(hand), db.refresh(big), db.refresh(nocost), db.refresh(ok)
    assert res["fixed"] == 2
    assert low.selling_price > Decimal("10") and low.margin_pct() >= 25
    assert hand.selling_price == Decimal("10")  # hand priced: untouched
    assert big.selling_price == Decimal("13.50")  # capped at +50% per run
    assert nocost.selling_price == Decimal("10") and ok.selling_price == Decimal("30")
    assert db.query(PriceHistory).filter(PriceHistory.product_id == low.id).count() == 1


def test_autofix_can_be_turned_off(db):
    S.set_value(db, "min_margin_pct", "25")
    S.set_value(db, "pod_mgr_autofix", "0")
    p = _p(db, "x", "mug", "10", "8")
    db.commit()
    assert M.run(db)["fixed"] == 0
    db.refresh(p)
    assert p.selling_price == Decimal("10")


def test_profit_by_type_and_errors(db):
    S.set_value(db, "min_margin_pct", "25")
    p = _p(db, "mugx", "mug", "20", "8")
    o = Order(store_order_id="o1", status="shipped", total=Decimal("40"), currency="USD")
    o.items.append(OrderItem(product_id=p.id, quantity=2, unit_price=Decimal("20"), unit_cost=Decimal("8"), title="mugx"))
    db.add(o)
    db.add(PodItem(design_id=1, connection_id=1, ptype="mug", status="error", error="product nahi mila"))
    db.commit()
    a = M.audit(db)
    b = a["by_type"]["mug"]
    assert b["sold"] == 2 and b["revenue"] == Decimal("40.00")
    assert b["profit"] == Decimal("40") - Decimal("16") - Decimal("1.20")  # fee 3% default
    assert a["errors"] == {"product nahi mila": 1}
    assert any("fail" in t for t in a["advice"])


def test_job_runs_through_the_scheduler_path(db):
    S.set_value(db, "business_pod", "on") if False else None
    _p(db, "j", "mug", "20", "8")
    db.commit()
    from types import SimpleNamespace
    res = run_job(db, SimpleNamespace(cfg=None), "pod_manager_run", trigger="manual")
    assert isinstance(res, dict)


def test_page_renders_and_run_button_works(tmp_path):
    from fastapi.testclient import TestClient
    from app.config import Config
    from app.main import create_app
    from tests.conftest import db_url_for
    cfg = Config(app_env="test", database_url=db_url_for(tmp_path, "pm"), secret_key="s" * 32, internal_api_key="k" * 32, admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    app = create_app(cfg)
    with TestClient(app) as c:
        assert c.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"}, follow_redirects=False).status_code in (302, 303)
        with app.state.database.SessionLocal() as s:
            _p(s, "pg", "mug", "10", "8")
            S.set_value(s, "min_margin_pct", "25")
            s.commit()
        html = c.get("/podmanager").text
        assert "POD Manager" in html and "kam margin" in html
        tok = html.split('name="csrf_token" value="')[1].split('"')[0] if 'name="csrf_token" value="' in html else ""
        r = c.post("/podmanager/run", data={"csrf_token": tok}, follow_redirects=False)
        assert r.status_code in (302, 303)
        with app.state.database.SessionLocal() as s:
            assert s.query(Product).filter(Product.sku == "pg").one().selling_price > Decimal("10")
        assert "POD Manager" in c.get("/podmanager?days=7").text
