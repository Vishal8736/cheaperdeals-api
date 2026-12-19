"""v24.66: many more POD product types, Listing Guard (one design = one listing), guest link for the private dashboard."""
from decimal import Decimal

from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app
from app.models import Design, Product
from app.services import pod_art, pod_copy, pod_guard, pod_publish as PP


def test_new_types_are_complete_and_pickable():
    new = ["canvas", "framed_poster", "wallpaper", "tapestry", "blanket", "pillow", "shower_curtain", "towel", "puzzle", "notebook", "cap", "apron", "clock", "coaster", "desk_mat"]
    for k in new:
        t = PP.PRODUCT_TYPES[k]
        assert {"label", "words", "avoid", "prefer", "colors", "price", "canvas", "fill"} <= set(t), k
        assert k in PP.SHIP_DEFAULT and k in pod_art.FITS and k in pod_copy._ABOUT, k
    cat = [{"title": "Wallpaper sample"}, {"title": "Peel & Stick Wall Mural"}, {"title": "Wallpaper roll premium"}]
    assert PP.pick_title(cat, PP.PRODUCT_TYPES["wallpaper"], key=lambda x: x["title"])["title"] == "Wallpaper roll premium"
    only_alt = [{"title": "Cotton Throw Blanket"}]
    assert PP.pick_title(only_alt, PP.PRODUCT_TYPES["blanket"], key=lambda x: x["title"]) is not None
    assert PP.pick_title([{"title": "Baby blanket"}], PP.PRODUCT_TYPES["blanket"], key=lambda x: x["title"]) is None


def test_mockups_draw_for_every_type():
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGBA", (200, 100), (200, 30, 30, 255)).save(buf, "PNG")
    for k in PP.PRODUCT_TYPES:
        assert pod_art.mockup(buf.getvalue(), k)[:2] == b"\xff\xd8", k


def _p(db, i, title, spid, **kw):
    d = dict(store_product_id=f"s{i}", sku=f"k{i}", title=title, supplier_vid=f"v{i}", supplier_price=Decimal("8"), selling_price=Decimal("20"), kind="pod",
             listing_status="listed", active=True, stock=9, supplier_connection_id=2, supplier_product_id=spid)
    d.update(kw)
    p = Product(**d)
    db.add(p)
    db.flush()
    return p


def test_guard_scan_and_fix(db):
    assert pod_guard.norm("The Class, is IN session!") == pod_guard.norm("class is in session")
    assert pod_guard.design_of("Class Is In Session - Mug / White / 12 oz") == "class is in session"
    a1 = _p(db, 1, "Class Is In Session - Mug / White / 11 oz", "100")
    a2 = _p(db, 2, "Class Is In Session - Mug / White / 15 oz", "100")  # same supplier product: one listing
    b = _p(db, 3, "Class is in session! - T-shirt / Black / M", "200")  # same design, another product
    c = _p(db, 4, "Other Slogan - Mug / White / 11 oz", "300")
    sold = _p(db, 5, "Class Is In Session - Poster", "400")
    assert [g["design"] for g in pod_guard.scan(db)] == ["class is in session"]
    g = pod_guard.scan(db)[0]
    assert g["keep"] == a1.id and set(g["extra"]) == {b.id, sold.id}
    r = pod_guard.fix(db)
    assert r["hidden"] == 2
    assert db.get(Product, a1.id).listing_status == "listed" and db.get(Product, a2.id).active
    assert db.get(Product, b.id).listing_status == "draft" and not db.get(Product, b.id).active
    assert db.get(Product, c.id).active
    assert pod_guard.fix(db)["hidden"] == 0


def test_guard_blocks_reused_slogan(db):
    db.add(Design(token="t1", text="Coffee Then Code", png=b"x"))
    db.flush()
    assert pod_guard.used(db, "coffee, then CODE!")
    assert not pod_guard.used(db, "Tea then sleep")


def test_guest_link_opens_only_the_gate(tmp_path):
    import re
    from starlette.testclient import TestClient as TC
    cfg = Config(app_env="test", database_url=f"sqlite:///{tmp_path}/g.db", secret_key="s" * 32, internal_api_key="k" * 32,
                 admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    app = create_app(cfg)
    with TestClient(app) as owner:
        owner.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"})
        r = owner.get("/mobileapp")
        assert "Guest link" in r.text
        tok = re.search(r'name="csrf[^"]*" value="([^"]+)"', r.text)
        r = owner.post("/mobileapp/guest", data={"csrf_token": tok.group(1) if tok else ""}, follow_redirects=True)
        m = re.search(r"/guest/([A-Za-z0-9_-]+)", r.text)
        assert m, r.text[:300]
        t = m.group(1)
        assert "test-pass" not in r.text
        guest = TC(app)
        assert guest.get("/guest/bad").status_code == 404
        assert guest.get(f"/guest/{t}").status_code == 200  # preview does not use it up
        r = guest.post(f"/guest/{t}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login" and "cd_gate" in r.headers.get("set-cookie", "")
        assert guest.get("/mobileapp", follow_redirects=False).status_code != 200  # the gate is open, but there is NO login
        assert guest.post(f"/guest/{t}", follow_redirects=False).status_code == 404  # one time only


def test_guard_never_treats_colour_size_variants_as_repeats_and_restores_hidden_ones(db):
    """v24.69: live data lost 200 variants because 'supplier_product_id' is '<product>:<variant>' for Printful/Printify."""
    tees = [_p(db, i, f"Dogs Make Me Happy - T-shirt / Tan / {s}", f"900:{i}") for i, s in enumerate(("XS", "S", "M", "L"), start=10)]
    assert pod_guard.scan(db) == [] and pod_guard.fix(db)["hidden"] == 0
    # variants hidden by the old guard (plain draft + inactive, no reason) come back because a sibling is on the shop
    for p in tees[1:]:
        p.listing_status, p.active = "draft", False
    db.flush()
    r = pod_guard.fix(db)
    assert r["restored"] == 3 and all(p.active and p.listing_status == "listed" for p in tees)
    # a real second listing of the same design is still hidden, with a reason, and is NOT brought back
    dup = _p(db, 30, "Dogs Make Me Happy - Mug / White", "777:1")
    dup2 = _p(db, 31, "Dogs Make Me Happy - Mug / White 15", "777:2")
    r = pod_guard.fix(db)
    assert r["hidden"] == 2 and dup.hidden_reason == "listing_guard" and not dup.active and not dup2.active
    assert pod_guard.fix(db)["restored"] == 0 and not dup.active  # no flip-flop
    # a variant hidden for another reason stays hidden
    why = _p(db, 40, "Dogs Make Me Happy - T-shirt / Tan / XXL", "900:99", listing_status="draft", active=False, hidden_reason="stock gone")
    assert pod_guard.fix(db)["restored"] == 0 and not why.active
