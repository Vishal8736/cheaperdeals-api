"""v24.70: all POD types ticked by default, real-id variant grouping, cheap US pricing, Listing Reviewer, Site Auditor/Guard, one-time reset."""
from decimal import Decimal
from types import SimpleNamespace

from app.models import Design, PodItem, Product
from app.services import pod_designer as D, pod_publish as PP, pod_relist, pod_reviewer, settings_service as S, shop, site_watch


def _p(db, i, title="Cat Lover - Mug / White", spid="900:1", **kw):
    d = dict(store_product_id=f"s{i}", sku=f"k{i}", title=title, supplier_vid=f"v{i}", supplier_price=Decimal("10"), selling_price=Decimal("12"), kind="pod",
             listing_status="listed", active=True, stock=9, supplier_connection_id=2, supplier_product_id=spid, category="Mug",
             description="Nice mug", image_url="https://x.example/shop/mockup/abc/mug.jpg")
    d.update(kw)
    p = Product(**d)
    db.add(p)
    db.flush()
    return p


def test_every_type_is_ticked_by_default(db):
    assert set(D.config(db)["types"]) == set(PP.PRODUCT_TYPES)
    S.set_value(db, "pod_types", "")
    assert set(D.config(db)["types"]) == set(PP.PRODUCT_TYPES)
    S.set_value(db, "pod_types", "mug,canvas")
    assert D.config(db)["types"] == ["mug", "canvas"]


def test_printful_style_ids_group_into_one_card(db):
    rows = []
    for i, (c, s) in enumerate([("Tan", "S"), ("Tan", "M"), ("Black", "S")]):
        p = _p(db, i, f"Dogs - T-shirt / {c} / {s}", f"900:{i}", category="T-shirt (cotton)")
        rows.append((p, shop._item(p)))
    out = shop.group_variants(rows, db)
    assert len(out) == 1 and len(out[0]["variants"]) == 3


def test_cheap_pricing_defaults(db):
    assert PP.cheap_markup(db) == Decimal("20") and PP.pod_min_margin(db) == Decimal("8")
    S.set_value(db, "pod_cheap_pct", "15")
    assert PP.cheap_markup(db) == Decimal("15")


def test_reviewer_blocks_flat_design_and_bad_price(db):
    cfg = SimpleNamespace(public_url="https://shop.example")
    ok = _p(db, 1)
    assert pod_reviewer.review(db, ok, None, cfg)[0]
    flat = _p(db, 2, image_url="https://printful.example/flat.png")
    assert any("mockup" in b for b in pod_reviewer.rules(db, flat, None, cfg))
    assert pod_reviewer.rules(db, flat, None, SimpleNamespace(public_url="http://localhost")) == []  # no https = no mockups possible
    loss = _p(db, 3, selling_price=Decimal("9"))
    assert any("keemat" in b for b in pod_reviewer.rules(db, loss, None, cfg))
    r = pod_reviewer.audit_live(db, cfg)
    assert flat.listing_status == "draft" and not flat.active and flat.hidden_reason.startswith("review") and ok.active and r["hidden"] == 2


def test_site_auditor_and_guard(db):
    good = _p(db, 1)
    noimg = _p(db, 2, spid="5:1", image_url="")
    man = _p(db, 3, spid="6:1", image_url="", manual_override=True)
    r = site_watch.audit(db)
    assert r["no_image"] == 2 and r["hidden"] == 1 and good.active and not noimg.active and man.active
    cfg = SimpleNamespace(secret_key="short", is_prod=False, public_url="http://x", private_gate=False, shop_origins="*", admin_password="a", admin_password_hash="", internal_api_key="k", app_env="test")
    g = site_watch.guard(db, cfg)
    assert len(g["fix"]) == 7 and not g["ok"]


def test_reset_runs_once_and_is_noop_on_empty_install(db):
    cfg = SimpleNamespace(database_url="sqlite://", backup_dir="/tmp/x")
    assert pod_relist.reset_once(db, cfg) == {"done": False, "empty": True}
    assert pod_relist.reset_once(db, cfg) == {"done": False}
    S.set_value(db, pod_relist.RESET_FLAG, "")
    p = _p(db, 1)
    db.add(Design(text="Old", token="t1", style="s", palette="p", niche="n", source="builtin", png=b"x"))
    db.flush()
    pod_relist.backup = lambda c, d: "bk"
    r = pod_relist.reset_once(db, cfg)
    assert r["done"] and r["designs"] == 1 and db.query(Product).filter(Product.id == p.id).count() == 0
    assert pod_relist.reset_once(db, cfg) == {"done": False}


def test_v2471_colour_mockup_bullets_and_store_agents(db, tmp_path):
    from app.services import pod_art, store_agents
    p1 = _p(db, 1, "Dogs - T-shirt / Black / S", "900:1", category="T-shirt", description="Soft cotton tee. Unisex fit. Printed just for you.")
    p2 = _p(db, 2, "Dogs - T-shirt / Tan / S", "900:2", category="T-shirt", description="Soft cotton tee. Unisex fit. Printed just for you.")
    out = shop.group_variants([(p1, shop._item(p1)), (p2, shop._item(p2))], db)
    vs = out[0]["variants"]
    assert vs[0]["img"].endswith("?c=1F2430") and vs[1]["img"].endswith("?c=D2B48C")
    assert out[0]["bullets"] == ["Soft cotton tee", "Unisex fit", "Printed just for you"] and "business days" in out[0]["delivery"]
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (200, 200), "#ff0000").save(buf, "PNG")
    a, b = pod_art.mockup(buf.getvalue(), "tshirt", "", ""), pod_art.mockup(buf.getvalue(), "tshirt", "", "D2B48C")
    assert a != b
    store_agents.seo(db)
    assert "printed on demand" in p1.description.lower()
    p1.selling_price = Decimal("9")  # below cost: Price Watch lifts it to the floor
    db.flush()
    assert store_agents.price_watch(db) >= 1 and p1.selling_price > Decimal("10")
    assert store_agents.backup_check(db, None) == "no-backups"


def test_v2472_autopilot_pauses_failing_types_learns_and_tunes(db):
    from datetime import timedelta
    from app.db import utcnow
    from app.models import Order, OrderItem
    from app.services import pod_autopilot as AP, pod_agent
    for i in range(4):
        db.add(PodItem(design_id=100 + i, connection_id=1, ptype="puzzle", status="error", title=f"x{i}", error="Printful: catalog mein nahi mila"))
    db.flush()
    assert AP.pause_failing_types(db) == ["puzzle"] and "puzzle" in AP.skipped(db)
    assert AP.pause_failing_types(db) == []  # already resting
    S.set_value(db, "pod_autopilot", "0")
    assert AP.skipped(db) == set()
    S.set_value(db, "pod_autopilot", "1")
    # sales teach: a sold mug moves "mug" ahead of equally-used types
    mug = _p(db, 7, "Cat Lover - Mug / White", "55:1", category="Mug")
    d = Design(text="Cat Lover", token="tk9", style="s", palette="p", niche="pets", source="builtin", png=b"x")
    db.add(d)
    o = Order(store_order_id="o1", status="delivered", total=Decimal("12"), currency="USD", created_at=utcnow())
    o.items.append(OrderItem(product_id=mug.id, quantity=2, unit_price=Decimal("12"), unit_cost=Decimal("10"), title="Cat Lover - Mug"))
    db.add(o)
    db.flush()
    assert AP.type_bonus(db)["mug"] == 4 and AP.winner_niche(db, ["pets", "x"]) == "pets"
    assert pod_agent.pick_type(db, ["tshirt", "mug"]) == "mug"
    # many ok items -> daily +1; many errors -> -1
    for i in range(30):
        db.add(PodItem(design_id=200 + i, connection_id=1, ptype="mug", status="listed", title=f"ok{i}", created_at=utcnow()))
    db.flush()
    assert AP.tune_daily(db) == 5
