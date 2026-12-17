"""v24.52: no doubled 87%, 3D + texture designs, designs that suit their product, one product per agent step, per-product shipping."""
import io
from decimal import Decimal

import pytest
from PIL import Image

from app.models import Connection, Design, PodItem, Product
from app.services import pod_agent, pod_art as A, pod_designer as D, pod_publish as PP, shop
from app.services import settings_service as S


def _png(b):
    im = Image.open(io.BytesIO(b))
    im.load()
    return im


def test_loading_layout_shows_one_percent_only(monkeypatch):
    seen = []
    real = A.D._font
    from PIL import ImageDraw
    orig = ImageDraw.ImageDraw.text
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", lambda self, xy, text, *a, **k: (seen.append(text), orig(self, xy, text, *a, **k))[1])
    A.render("reaction:loading", False, A.PAL[0], "Loading Personality 87%")
    assert sum(t.count("87%") for t in seen) == 1  # the caption already says it (drawn once, as part of the caption): no second label
    seen.clear()
    A.render("reaction:loading", False, A.PAL[0], "Loading Personality")
    assert sum(1 for t in seen if t.strip().endswith("%")) == 1  # no percent in the caption: exactly one label


def test_new_families_are_appended_and_old_indexes_did_not_move():
    old = [f for f in A.FORMS if f.split(":")[0] not in A.ART3D]
    assert A.FORMS[:len(old)] == old  # stored styles are indexes: the old ones must keep their place
    assert len(A.FORMS) - len(old) >= 1800
    assert A.space()["designs"] >= 40000
    assert len(set(A.FORMS)) == len(A.FORMS)


@pytest.mark.parametrize("fam", A.ART3D)
def test_every_new_family_renders_a_transparent_png_that_is_not_empty(fam):
    form = next(f for f in A.FORMS if f.split(":")[0] == fam)
    im = _png(A.render(form, False, A.PAL[3], "Monday Mood On"))
    assert im.mode == "RGBA" and im.size[0] >= 1500
    a = im.getchannel("A")
    lo, hi = a.getextrema()
    assert lo == 0 and hi > 200  # transparent around, solid inside
    assert sum(1 for v in a.resize((50, 60)).getdata() if v > 128) > 100


def test_3d_looks_shaded_not_flat():
    im = _png(A.render("inf:circle:single", False, A.PAL[0])).convert("RGB")
    cx = im.size[0] // 2
    colours = {im.getpixel((cx + dx, im.size[1] // 2 + dy)) for dx in range(-900, 900, 60) for dy in range(-900, 900, 60)}
    assert len(colours) > 40


def test_hand_embroidery_never_goes_on_a_mug_a_bottle_a_phone_case_or_a_mouse_pad():
    for t in ("mug", "bottle", "phone_case", "mousepad"):
        assert not set(A.FITS[t]) & set(A.EMBROIDERY)
        used = set()
        for n in range(150):
            form, hoop, pal = A.pick(used, n, None, t)
            assert form.split(":")[0] in A.FITS[t] and not hoop
            used.add(A.key_of(form, hoop, pal))
    assert set(A.EMBROIDERY) <= set(A.FITS["tshirt"]) and set(A.EMBROIDERY) <= set(A.FITS["tote"])
    assert set(A.FITS) >= set(PP.PRODUCT_TYPES)


def test_kadhai_niche_on_a_mug_falls_back_to_a_look_that_suits_a_mug(db):
    for i in range(6):
        d = D.make_design(db, "kadhai", f"Stitch Please {i}", "builtin", ptype="mug", art=None)
        form, _ = A.parse_key(d.style)
        assert form.split(":")[0] in A.FITS["mug"], form
    t = D.make_design(db, "kadhai", "Stitch Please Tee", "builtin", ptype="tshirt")
    assert A.parse_key(t.style)[0].split(":")[0] in A.FITS["tshirt"]


def test_text_forms_use_the_caption():
    a = A.render("puffy:0", False, A.PAL[0], "ALPHA")
    b = A.render("puffy:0", False, A.PAL[0], "OMEGA BETA GAMMA")
    assert a != b


class _Adapter:
    pass


def test_agent_makes_one_product_per_design_and_rotates_products(db, monkeypatch):
    for ctype in ("pod_printful", "pod_printify"):
        db.add(Connection(kind="supplier", type=ctype, name=ctype, enabled=True))
    S.set_value(db, "pod_types", "tshirt,mug,phone_case")
    S.set_value(db, "pod_niches", "positive")
    S.set_value(db, "pod_batch", "3")
    S.set_value(db, "pod_daily", "30")
    S.set_value(db, "paused", "false")
    db.commit()
    calls = []

    def fake(db_, rt, cfg, design, conn, ptype):
        it = PodItem(design_id=design.id, connection_id=conn.id, ptype=ptype, status="listed", title="x")
        db_.add(it)
        db_.flush()
        calls.append((design.id, conn.type, ptype))
        return it
    monkeypatch.setattr(PP, "publish_item", fake)
    monkeypatch.setattr("app.services.art.try_art", lambda *a, **k: None)
    res = pod_agent.run(db, object(), type("C", (), {"public_url": "https://x"})())
    assert res["designs"] == 3 and res["products"] == 6
    by_design: dict[int, set] = {}
    for did, ctype, pt in calls:
        by_design.setdefault(did, set()).add(pt)
    assert all(len(v) == 1 for v in by_design.values())  # a design is for ONE product
    assert sorted(next(iter(v)) for v in by_design.values()) == ["mug", "phone_case", "tshirt"]  # each product got its turn
    assert {c[1] for c in calls} == {"pod_printful", "pod_printify"}  # ... and went to every connected store
    assert db.query(Design).count() == 3


def _pod_product(db, sku, ptype, price="20"):
    p = Product(store_product_id=sku, sku=sku, title=sku, selling_price=Decimal(price), supplier_price=Decimal("5"), stock=50, kind="pod",
                category=PP.PRODUCT_TYPES[ptype]["label"] if ptype else "Stuff", listing_status="listed", active=True)
    db.add(p)
    db.flush()
    return p


def test_shipping_follows_the_product_type(db):
    S.set_value(db, "shop_ship_flat", "4.99")
    S.set_value(db, "shop_free_over", "0")
    tee, mug, sticker = _pod_product(db, "t1", "tshirt"), _pod_product(db, "m1", "mug"), _pod_product(db, "s1", "sticker")
    other = _pod_product(db, "o1", "")
    other.kind = "dropship"
    db.commit()
    q = lambda *ids: shop.quote(db, [{"id": i.id, "qty": 1} for i in ids], "USD")["ship_usd"]
    assert q(mug) == Decimal("6.99") and q(sticker) == Decimal("2.99") and q(tee) == Decimal("4.99")
    assert q(mug, tee) == Decimal("8.99")  # 6.99 + 40% of 4.99, rounded  # dearest in full, the rest at 40%
    assert q(other) == Decimal("4.99")  # not POD: the flat fee as before
    assert q(mug, other) == Decimal("6.99") + Decimal("4.99")
    S.set_value(db, "pod_ship_mug", "9.50")
    assert q(mug) == Decimal("9.50")
    S.set_value(db, "shop_free_over", "30")
    assert shop.quote(db, [{"id": mug.id, "qty": 2}], "USD")["ship_usd"] == Decimal("0.00")  # free-over still wins


def test_free_shipping_mode_adds_it_to_the_price_and_charges_nothing(db):
    S.set_value(db, "pod_ship_mode", "free")
    S.set_value(db, "shop_free_over", "0")
    mug = _pod_product(db, "m2", "mug")
    db.commit()
    assert shop.quote(db, [{"id": mug.id, "qty": 1}], "USD")["ship_usd"] == Decimal("0.00")
    assert PP.ship_mode(db) == "free" and PP.ship_estimate(db, "mug") == Decimal("6.99")


def test_pod_page_saves_shipping(tmp_path):
    from fastapi.testclient import TestClient
    from app.config import Config
    from app.main import create_app
    from tests.conftest import db_url_for
    cfg = Config(app_env="test", database_url=db_url_for(tmp_path, "ship"), secret_key="s" * 32, internal_api_key="k" * 32, admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    app = create_app(cfg)
    with TestClient(app) as c:
        r = c.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"}, follow_redirects=False)
        assert r.status_code in (302, 303)
        html = c.get("/pod/settings").text
        assert "ship_mug" in html and "pod_ship_mode" in html
        tok = html.split('name="csrf_token" value="')[1].split('"')[0] if 'name="csrf_token" value="' in html else ""
        r = c.post("/pod/settings", data={"csrf_token": tok, "ship_mug": "8.25", "pod_ship_mode": "free", "types": ["mug"]}, follow_redirects=False)
        assert r.status_code in (302, 303)
        assert "8.25" in c.get("/pod/settings").text
