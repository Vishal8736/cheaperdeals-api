"""v24.68: Design Finder (public-domain only), doubled-title fix, stale CJ alerts."""
import io
import json
import re
from decimal import Decimal

from fastapi.testclient import TestClient
from PIL import Image

from app.config import Config
from app.main import create_app
from app.models import Alert, Connection, Design, PodItem, Product
from app.services import assistant, pod_care, pod_finder as FD, settings_service as S


def _img(w=1600, h=1200, flat=False):
    im = Image.new("RGB", (w, h), (200, 30, 30))
    if not flat:
        for x in range(0, w, 40):
            for y in range(0, h, 40):
                im.putpixel((x, y), (x % 255, y % 255, 90))
        from PIL import ImageDraw
        d = ImageDraw.Draw(im)
        d.ellipse((w // 4, h // 4, 3 * w // 4, 3 * h // 4), fill=(20, 120, 200))
        d.rectangle((w // 3, h // 3, w // 2, h // 2), fill=(240, 220, 40))
    b = io.BytesIO()
    im.save(b, "JPEG")
    return b.getvalue()


def _fake_net(monkeypatch, met=None, aic=None, ov=None, blob=None):
    monkeypatch.setattr(assistant, "configured", lambda db: False)
    monkeypatch.setitem(FD.SEARCH, "met", lambda q, n: list(met or []))
    monkeypatch.setitem(FD.SEARCH, "aic", lambda q, n: list(aic or []))
    monkeypatch.setitem(FD.SEARCH, "openverse", lambda q, n: list(ov or []))
    monkeypatch.setattr(FD, "_get_bytes", lambda url: blob if blob is not None else _img())


def _c(src, sid, title, **kw):
    d = {"source": src, "sid": sid, "title": title, "url": f"https://img.example/{sid}.jpg", "license": "CC0", "page": f"https://src.example/{sid}", "by": "Someone"}
    d.update(kw)
    return d


def test_finder_keeps_only_clean_new_pictures_and_logs_provenance(db, monkeypatch):
    _fake_net(monkeypatch, met=[_c("met", "1", "Blue Birds in a Garden"), _c("met", "2", "Batman and Robin poster"), _c("met", "3", "Portrait of a Lady"), _c("met", "4", "Sunflowers Field")])
    r = FD.fetch(db, "", "wall", 4, sources=("met",))
    assert r["got"] == 2
    rows = db.query(Design).filter(Design.source == "found").all()
    assert {d.text for d in rows} == {"Blue Birds in a Garden", "Sunflowers Field"}
    assert all(d.png and d.niche.endswith("|wall") and d.palette == "met" for d in rows)
    h = FD.history(db)
    assert {x["title"] for x in h} == {"Blue Birds in a Garden", "Sunflowers Field"} and all(x["license"] and x["page"] for x in h)
    assert FD.provenance(db, rows[0].token)["source"] == "met"
    r2 = FD.fetch(db, "", "wall", 4, sources=("met",))  # same pictures again: nothing new
    assert r2["got"] == 0 and db.query(Design).filter(Design.source == "found").count() == 2


def test_finder_rejects_small_flat_and_broken_downloads(db, monkeypatch):
    _fake_net(monkeypatch, met=[_c("met", "1", "Tiny Bird")], blob=_img(300, 300))
    assert FD.fetch(db, "", "wall", 2, sources=("met",))["got"] == 0
    _fake_net(monkeypatch, met=[_c("met", "2", "Red Field")], blob=_img(flat=True))
    assert FD.fetch(db, "", "wall", 2, sources=("met",))["got"] == 0
    _fake_net(monkeypatch, met=[_c("met", "3", "Not A Picture")], blob=b"<html>nope</html>")
    assert FD.fetch(db, "", "wall", 2, sources=("met",))["got"] == 0
    assert db.query(Design).count() == 0


def test_source_errors_do_not_raise_and_badge_is_round(db, monkeypatch):
    def boom(q, n):
        raise RuntimeError("net down")
    _fake_net(monkeypatch, aic=[_c("aic", "9", "Water Lilies Study")])
    monkeypatch.setitem(FD.SEARCH, "met", boom)
    r = FD.fetch(db, "", "badge", 1, sources=("met", "aic"))
    assert r["got"] == 1 and any("met" in e for e in r["errors"])
    d = db.query(Design).one()
    im = Image.open(io.BytesIO(d.png)).convert("RGBA")
    assert im.getpixel((0, 0))[3] == 0 and im.getpixel((im.width // 2, im.height // 2))[3] == 255 and im.width == im.height


def test_only_three_sources_exist():
    assert {s[0] for s in FD.SOURCES} == {"met", "aic", "openverse"} == set(FD.SEARCH)


def test_next_design_pool_and_product_group(db, monkeypatch):
    _fake_net(monkeypatch, met=[_c("met", "1", "Mountain Lake View")])
    d = FD.next_design(db, "nature", "canvas")  # nothing in the pool: a small fetch happens
    assert d is not None and d.niche.endswith("|wall")
    S.set_value(db, "pod_finder_on", "false")
    assert FD.next_design(db, "nature", "canvas") is None
    assert FD.group_of("canvas") == "wall" and FD.group_of("mug") == "badge"


def test_use_found_share_is_spread_evenly(db):
    S.set_value(db, "pod_finder_share", "50")
    assert [FD.use_found(db, k) for k in range(1, 7)] == [False, True, False, True, False, True]
    S.set_value(db, "pod_finder_share", "0")
    assert not any(FD.use_found(db, k) for k in range(1, 20))
    S.set_value(db, "pod_finder_share", "100")
    assert all(FD.use_found(db, k) for k in range(1, 20))


def test_agent_puts_found_pictures_on_products_without_using_the_daily_cap(db, monkeypatch):
    from app.services import pod_agent, pod_publish as PP
    db.add(Connection(kind="supplier", type="pod_printful", name="pf", enabled=True))
    for k, v in (("pod_types", "canvas"), ("pod_niches", "positive"), ("pod_batch", "2"), ("pod_daily", "2"), ("paused", "false"), ("pod_finder_share", "100")):
        S.set_value(db, k, v)
    db.commit()
    _fake_net(monkeypatch, met=[_c("met", "1", "Blue Birds"), _c("met", "2", "Red Poppies")])
    FD.bulk(db, "", "wall", 2)
    assert db.query(Design).filter(Design.source == "found").count() == 2
    made = []

    def fake(db_, rt, cfg, design, conn, ptype):
        made.append(design.source)
        it = PodItem(design_id=design.id, connection_id=conn.id, ptype=ptype, status="listed", title="x")
        db_.add(it)
        db_.flush()
        return it
    monkeypatch.setattr(PP, "publish_item", fake)
    res = pod_agent.run(db, object(), type("C", (), {"public_url": "https://x"})())
    assert made == ["found", "found"] and res["designs"] == 2  # the 2 pool pictures were not counted before being used, so the cap of 2 still allowed both


def test_care_keeps_found_pictures(db):
    d = Design(token="fx", text="Blue Birds", style="found", palette="met", source="found", png=b"x" * 10)
    db.add(d)
    db.flush()
    d.created_at = d.created_at.replace(year=2020)
    pod_care.compact_designs(db)
    assert db.get(Design, d.id).png == b"x" * 10


def test_doubled_titles_fixed_at_import_and_repaired(db):
    from app.connectors.pod import _join_title
    assert _join_title("Dogs - T-shirt", "Dogs - T-shirt / Tan / XS") == "Dogs - T-shirt / Tan / XS"
    assert _join_title("Mug", "White / 11 oz") == "Mug - White / 11 oz"
    p = Product(store_product_id="a", sku="a", title="Dogs Make Me Happy - T-shirt - Dogs Make Me Happy - T-shirt / Tan Triblend / XS", supplier_price=Decimal("1"), selling_price=Decimal("2"), kind="pod")
    ok = Product(store_product_id="b", sku="b", title="Mug - White / 11 oz", supplier_price=Decimal("1"), selling_price=Decimal("2"), kind="pod")
    db.add_all([p, ok])
    db.flush()
    assert pod_care.repair_titles(db) == 1
    assert p.title == "Dogs Make Me Happy - T-shirt / Tan Triblend / XS" and ok.title == "Mug - White / 11 oz"


def test_stale_cj_wallet_alerts_close_only_when_dropship_is_off(db):
    from app.services import mode
    a = Alert(level="warning", source="supplier", message="CJ wallet mein sirf $0.0 bacha hai (limit $20). Paisa add karo", dedupe_key="cj1")
    other = Alert(level="warning", source="supplier", message="Printful ne dikkat batayi", dedupe_key="pf1")
    db.add_all([a, other])
    db.flush()
    mode.set_on(db, "dropship", True)
    pod_care.clean_alerts(db)
    assert not a.resolved
    mode.set_on(db, "dropship", False)
    pod_care.clean_alerts(db)
    assert a.resolved and not other.resolved


def test_finder_page_and_bulk_route(tmp_path, monkeypatch):
    _fake_net(monkeypatch, met=[_c("met", "1", "Blue Birds"), _c("met", "2", "Red Poppies")])
    cfg = Config(app_env="test", database_url=f"sqlite:///{tmp_path}/f.db", secret_key="s" * 32, internal_api_key="k" * 32, admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    app = create_app(cfg)
    with TestClient(app) as c:
        c.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"})
        r = c.get("/pod/finder")
        assert r.status_code == 200 and "public domain" in r.text and "Bulk download" in r.text and "Design Finder" in r.text
        t = (re.search(r'name="csrf[^"]*" value="([^"]+)"', r.text) or re.search(r"(x)", "x")).group(1)
        r = c.post("/pod/finder/bulk", data={"csrf_token": t, "group": "wall", "count": "2", "niche": ""}, follow_redirects=True)
        assert "2 design pool me aaye" in r.text and "Blue Birds" in r.text
        r = c.post("/pod/finder/settings", data={"csrf_token": t, "on": "off", "share": "30"}, follow_redirects=True)
        assert "Design Finder settings save" in r.text and 'value="30"' in r.text
        assert "POD Design Finder" in c.get("/fw/pod/agents").text
