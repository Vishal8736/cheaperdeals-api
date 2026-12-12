"""v24.51: kadhai (embroidery) + original mascot designs, per-product print shapes, drawn mockups, colours, auto retry, AI art key from the gateway."""
import hashlib
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Config
from app.main import create_app
from app.models import Connection, Design, PodItem
from app.services import aigw, art, pod_agent, pod_art as A, pod_designer as D, pod_publish as PP
from app.services import settings_service as S
from tests.conftest import db_url_for

FAMILIES = ["cs", "phulkari", "kantha", "mandala", "paisley", "wreath", "sampler", "sprig", "mascot", "reaction"] + list(A.ART3D)


def _png(b):
    im = Image.open(io.BytesIO(b))
    im.load()
    return im


def test_design_space_is_big_and_forms_are_unique():
    sp = A.space()
    assert sp["forms"] >= 1500 and sp["designs"] >= 12 * 1500
    assert len(set(A.FORMS)) == len(A.FORMS)
    assert {f.split(":")[0] for f in A.FORMS} == set(FAMILIES)


def test_pick_never_repeats_and_keys_round_trip():
    used, got = set(), []
    for n in range(400):
        f, h, pal = A.pick(used, n)
        k = A.key_of(f, h, pal)
        assert k not in used and len(k[0]) <= 24 and len(k[1]) <= 24
        assert A.parse_key(k[0]) == (f, h)
        used.add(k)
        got.append(f.split(":")[0])
    assert len(set(got)) >= 8  # scrambled walk: many families, not one after another
    assert A.pick(used, 0, ("reaction",)) is not None
    only = {A.key_of(f, False, p) for f in A.FORMS if f.startswith("reaction") for p in A.PAL}
    assert A.pick(only, 0, ("reaction",)) is None


@pytest.mark.parametrize("fam", FAMILIES)
def test_every_family_renders_a_real_transparent_png(fam):
    form = next(f for f in A.FORMS if f.split(":")[0] == fam)
    png = A.render(form, form.startswith(A.HOOPABLE), "peacock", "Not Today Brain")
    im = _png(png)
    assert im.size == ((A.W // 2, A.H // 2) if fam in A.SOFT else (A.W, A.H)) and im.mode == "RGBA"
    assert im.split()[3].getbbox() is not None  # something is drawn
    assert im.getpixel((5, 5))[3] == 0          # and the corner stays transparent


def test_different_forms_and_palettes_give_different_pictures():
    forms = ["cs:heart", "cs:5", "cs:6", "phulkari:diamond:4", "kantha:circle:1", "mandala:12:4", "paisley:rosette:2", "wreath:14:5", "mascot:cup:cool:phones", "mascot:cup:cool:none"]
    hashes = {hashlib.md5(A.render(f, False, "saffron", "x y z")).hexdigest() for f in forms}
    assert len(hashes) == len(forms)
    assert A.render("mandala:12:4", False, "ocean") != A.render("mandala:12:4", False, "forest")


def test_per_product_print_shape_and_mug_wrap():
    master = A.render("mandala:12:4", False, "peacock")
    for t, spec in PP.PRODUCT_TYPES.items():
        out = _png(A.for_product(master, t))
        assert out.size == spec["canvas"], t
        assert out.split()[3].getbbox() is not None
    mug = _png(A.for_product(master, "mug"))
    a = mug.split()[3]
    assert a.crop((0, 0, mug.width // 2, mug.height)).getbbox() and a.crop((mug.width // 2, 0, mug.width, mug.height)).getbbox()  # printed on both sides of the handle


def test_mockup_is_a_jpeg_for_every_product():
    master = A.render("mascot:cloud:tired:none", False, "sunset", "Low Battery")
    for t in PP.PRODUCT_TYPES:
        im = _png(A.mockup(master, t, "sunset"))
        assert im.format == "JPEG" and im.size == (1000, 1000)


def test_kadhai_and_memes_niches_make_motif_designs_without_repeats(db):
    seen = set()
    for i in range(24):
        niche = "kadhai" if i % 2 else "memes"
        text = D.slogans(db, niche, 1)[0][0]
        d = D.make_design(db, niche, text, "builtin")
        assert d.source == "motif" and (d.style, d.palette) not in seen
        form, hoop = A.parse_key(d.style)
        assert form.split(":")[0] in D.MOTIF_NICHES[niche]
        seen.add((d.style, d.palette))
    other = [D.make_design(db, "coffee", D.slogans(db, "coffee", 1)[0][0], "builtin") for _ in range(6)]
    assert 1 <= sum(d.source == "motif" for d in other) <= 3  # one in three, the rest lettering
    S.set_value(db, "pod_motifs", "0")
    assert D.make_design(db, "kadhai", "Stitch Please Now", "builtin").source != "motif"


def test_captions_do_not_run_out_any_more(db):
    got = set()
    for _ in range(40):
        pick = D.slogans(db, "memes", 3)
        assert pick
        for t, src in pick:
            assert D.safe_text(t)
            got.add(t.lower())
            D.make_design(db, "memes", t, src, art=False)
    assert len(got) >= 120


def test_pick_variants_can_take_two_colours():
    vs = [{"id": i, "color": c, "size": s} for i, (c, s) in enumerate([(c, s) for c in ("Black", "White", "Navy") for s in "SML"])]
    spec = PP.PRODUCT_TYPES["tshirt"]
    one = PP.pick_variants(vs, spec)
    two = PP.pick_variants(vs, spec, n_colors=2)
    assert {v["color"] for v in one} == {"Black"} and {v["color"] for v in two} == {"Black", "White"} and len(two) == 6


class _Adapter:
    def __init__(self): self.calls = []
    def publish_design(self, **kw):
        self.calls.append(kw)
        return "99"


class _RT:
    def __init__(self, a): self.a = a
    def supplier_for(self, cid): return self.a


def test_publish_sends_each_product_its_own_print_file(db):
    d = D.make_design(db, "kadhai", "Stitch Please Now", "builtin")
    cfg = type("C", (), {"public_url": "https://x.example"})()
    for ctype in ("pod_printful", "pod_printify"):
        conn = Connection(kind="supplier", type=ctype, name=ctype, enabled=True)
        db.add(conn)
        db.flush()
        ad = _Adapter()
        PP.publish_item(db, _RT(ad), cfg, d, conn, "mug")
        kw = ad.calls[0]
        assert kw["n_colors"] == 2
        if ctype == "pod_printful":
            assert kw["design_url"] == f"https://x.example/shop/design/{d.token}.png?p=mug"
        else:
            assert _png(kw["png"]).size == (2700, 1100)
    assert PP.mockup_url(cfg, d, "mug") == f"https://x.example/shop/mockup/{d.token}/mug.jpg"
    assert PP.mockup_url(type("C", (), {"public_url": "http://localhost:8000"})(), d, "mug") == ""


def test_shop_serves_per_product_file_and_mockup(tmp_path):
    cfg = Config(app_env="test", database_url=db_url_for(tmp_path, "pm"), secret_key="s" * 32, internal_api_key="k" * 32, admin_username="owner$$x",
                 admin_password="test-pass-$$&&-9", timezone="UTC")
    app = create_app(cfg)
    app.state.database.drop_all()
    with TestClient(app) as c:
        with app.state.database.SessionLocal() as s:
            d = D.make_design(s, "memes", "Not Today Brain", "builtin")
            s.commit()
            tok = d.token
        r = c.get(f"/shop/design/{tok}.png?p=mug")
        assert r.status_code == 200 and _png(r.content).size == (2700, 1100)
        assert _png(c.get(f"/shop/design/{tok}.png").content).size == (A.W, A.H)
        m = c.get(f"/shop/mockup/{tok}/tshirt.jpg")
        assert m.status_code == 200 and m.headers["content-type"] == "image/jpeg"
        assert c.get(f"/shop/mockup/{tok}/spaceship.jpg").status_code == 404
        assert c.get("/shop/mockup/nothere/mug.jpg").status_code == 404
    app.state.database.drop_all()


def test_art_is_on_by_default_and_borrows_the_gateway_key(db):
    from app.services import shopcfg as C
    assert art.config(db)["on"] and not art.config(db)["key"]
    C.save_secret(db, "aigw_key_openai", "sk-gw")
    db.commit()
    assert art.config(db)["key"] and art._key(db) == "sk-gw" and art.ready(db)
    S.set_value(db, "art_base_url", "https://api.together.xyz")
    assert art._key(db) == ""
    S.set_value(db, "pod_ai_art", "0")
    assert not art.config(db)["on"]
    assert "embroidery" in art.prompt_for("kadhai", "Stitch Please") and "mascot" in art.prompt_for("memes", "Not Today Brain")


def test_auto_retry_skips_errors_that_can_never_work(db):
    d = D.make_design(db, "kadhai", "Stitch Please Now", "builtin")
    conn = Connection(kind="supplier", type="pod_printify", name="P", enabled=True)
    db.add(conn)
    db.flush()
    db.add_all([PodItem(design_id=d.id, connection_id=conn.id, ptype="mug", status="error", error="Printify catalog mein 'Mug' nahi mila."),
                PodItem(design_id=d.id, connection_id=conn.id, ptype="tote", status="error", error="Printify: HTTP 503")])
    db.commit()
    ad = _Adapter()
    cfg = type("C", (), {"public_url": "https://x.example"})()
    assert pod_agent.retry_errors(db, _RT(ad), cfg, 5) == 1
    assert len(ad.calls) == 1 and ad.calls[0]["title"].endswith("Tote bag")
    assert pod_agent.retry_errors(db, _RT(_Adapter()), cfg, 5, manual=True) == 1  # the button tries everything once
