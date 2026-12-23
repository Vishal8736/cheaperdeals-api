"""v24.54: rate-limit guard + paced agent, POD care agent, listing copy, design compaction, stronger text check."""
import time
from datetime import timedelta
from decimal import Decimal

import pytest

from app.adapters.base import SupplierError
from app.db import utcnow
from app.models import Design, Order, OrderItem, PodItem, Product, Connection
from app.scheduler import SCHEDULE
from app.services import agents, pod_agent, pod_care, pod_copy, pod_designer as D, pod_limiter as LIM, pod_publish as PP
from app.services import settings_service as S
from app.services.job_runner import JOB_AGENT


@pytest.fixture(autouse=True)
def _clean():
    LIM.reset()
    yield
    LIM.reset()


def test_agent_registered():
    assert "pod_care_run" in SCHEDULE and JOB_AGENT["pod_care_run"] == "podcare" and "podcare" in agents.AGENTS


def test_429_puts_host_on_growing_cooldown_and_blocks_calls(monkeypatch):
    from app.connectors import pod as C
    calls = []
    monkeypatch.setattr(C.AS, "request", lambda m, u, h, d: (calls.append(u), (429, b"slow down"))[1])
    monkeypatch.setattr(LIM, "MIN_GAP", {})
    monkeypatch.setattr(LIM, "DEFAULT_GAP", 0.0)
    with pytest.raises(SupplierError) as e:
        C._call("GET", "https://api.printful.com/x", {}, what="t")
    assert e.value.retryable
    first = LIM.cooling("api.printful.com")
    assert 50 < first <= 60
    with pytest.raises(SupplierError):  # no second request is sent while cooling
        C._call("GET", "https://api.printful.com/x", {}, what="t")
    assert len(calls) == 1
    assert LIM.cooling("api.printify.com") == 0  # the other supplier is not affected
    LIM.note_status("https://api.printful.com/x", 429)
    assert LIM.cooling("api.printful.com") > 100  # doubles
    assert LIM.any_cooling() > 100


def test_min_gap_between_calls(monkeypatch):
    monkeypatch.setattr(LIM, "MIN_GAP", {"h.test": 0.2})
    t = time.monotonic()
    LIM.wait_turn("https://h.test/a")
    LIM.wait_turn("https://h.test/b")
    LIM.wait_turn("https://h.test/c")
    assert time.monotonic() - t >= 0.38


def test_allowance_spreads_the_day():
    assert LIM.allowance(24, 0, 0.0, 2) == 2           # midnight: only one batch
    assert LIM.allowance(24, 0, 12.0, 2) == 14         # noon: half the day plus a batch
    assert LIM.allowance(24, 14, 12.0, 2) == 0
    assert LIM.allowance(24, 0, 23.9, 2) == 24         # never above the daily cap
    assert LIM.allowance(4, 4, 23.0, 2) == 0


def test_agent_waits_while_a_supplier_is_cooling_and_makes_nothing(db):
    db.add(Connection(kind="supplier", type="pod_printful", name="pf", enabled=True))
    db.commit()
    LIM.note_status("https://api.printful.com/x", 429)
    res = pod_agent.run(db, object(), object())
    assert res["designs"] == 0 and res["cooling"] > 0
    assert db.query(Design).count() == 0


def test_designs_are_dropped_and_drawn_again_identically(db):
    d = D.make_design(db, "positive", "Stay Humble Always", "builtin", art=False)
    m = D.make_design(db, "kadhai", "Stitch Please", "builtin", ptype="tshirt", art=None)
    old = {x.id: D.png_of(x) for x in (d, m)}
    for x in (d, m):
        x.created_at = utcnow() - timedelta(days=30)
    ai = Design(token="ai" * 12, niche="x", text="x", style="art", palette="", width=1, height=1, png=b"AIPIC", source="ai-art", created_at=utcnow() - timedelta(days=60))
    db.add(ai)
    db.commit()
    assert pod_care.compact_designs(db) == 2
    db.commit()
    assert d.png == b"" and ai.png == b"AIPIC"  # AI art is never dropped
    assert D.png_of(d) == old[d.id]
    assert D.png_of(m) == old[m.id]
    S.set_value(db, "pod_compact_days", "0")
    assert pod_care.compact_designs(db) == 0


def _pod(db, sku, title, cat="Misc", age=60, **kw):
    p = Product(store_product_id=sku, sku=sku, title=title, selling_price=Decimal("20"), supplier_price=Decimal("8"), stock=5, kind="pod", category=cat,
                listing_status="listed", active=True, listed_at=utcnow() - timedelta(days=age), supplier_connection_id=1, supplier_product_id=f"p{sku}:1",
                description="A nice product", image_url="https://x.example/shop/mockup/t/mug.jpg", **kw)
    db.add(p)
    db.flush()
    return p


def test_care_unsticks_tags_hides_and_reports_orders(db):
    db.add(PodItem(design_id=1, connection_id=1, ptype="mug", status="pending", title="Old pending", created_at=utcnow() - timedelta(hours=5)))
    db.add(PodItem(design_id=3, connection_id=1, ptype="mug", status="pending", title="Fresh pending", created_at=utcnow()))
    db.add(PodItem(design_id=2, connection_id=1, ptype="phone_case", status="listed", title="Cat Case"))
    untagged, dead, seller, hand, young = _pod(db, "u", "Cat Case"), _pod(db, "d", "Dead one", cat="Mug"), _pod(db, "s", "Seller", cat="Mug"), _pod(db, "h", "Hand", cat="Mug", manual_override=True), _pod(db, "y", "Young", cat="Mug", age=5)
    o = Order(store_order_id="oo", status="failed_manual", total=Decimal("20"), currency="USD", created_at=utcnow() - timedelta(days=3))
    o.items.append(OrderItem(product_id=seller.id, quantity=1, unit_price=Decimal("20"), unit_cost=Decimal("8"), title="Seller"))
    db.add(o)
    db.commit()
    res = pod_care.run(db)
    db.commit()
    assert res["unstuck"] == 1 and res["tagged"] == 1 and res["orders_waiting"] == 1
    assert untagged.category == PP.PRODUCT_TYPES["phone_case"]["label"]
    assert dead.listing_status == "draft" and seller.listing_status == "listed" and hand.listing_status == "listed" and young.listing_status == "listed"
    assert db.query(PodItem).filter(PodItem.title == "Old pending").one().status == "error"
    assert db.query(PodItem).filter(PodItem.title == "Fresh pending").one().status == "pending"
    S.set_value(db, "pod_hide_dead_days", "0")
    assert pod_care.hide_dead(db) == 0


def test_listing_copy_is_plain_and_type_specific():
    tee = pod_copy.description("tshirt", "Stay Humble", "positive")
    mug = pod_copy.description("mug", "Chai First", "chai", "Shipping keemat mein shamil hai.")
    assert '"Stay Humble"' in tee and "Size guide" in tee and "Size guide" not in mug
    assert "Shipping keemat mein shamil hai." in mug and "100%" not in tee


def test_leetspeak_and_spaced_brand_names_are_refused():
    for bad in ("P0k3mon fan", "n i n t e n d o", "Mickey vibes", "ST4RBUCKS addict", "B@tman forever"):
        assert not D.safe_text(bad), bad
    for ok in ("Good vibes only", "Chai lover", "Keep it simple!", "Stay humble"):
        assert D.safe_text(ok), ok
