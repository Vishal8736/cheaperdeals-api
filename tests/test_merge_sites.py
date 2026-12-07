"""v24.11: merged storefronts. Instead of one dedicated website per business, the website layer is grouped into 2 sites:
'shop' (dropship + print-on-demand - both already have a cart/checkout, so one purchase flow) and 'content' (affiliate + ebook -
both content/blog-traffic driven, neither has a cart: affiliate is a click-out link, ebook is its own buy-now + download).
Business ON/OFF and agents are completely unchanged; only the website grouping changed.
Everything here runs against fakes: no real Vercel, payment gateway or supplier was contacted."""
from __future__ import annotations

from decimal import Decimal

from app.models import Connection, Post, Product
from app.services import business as BZ
from app.services import hosting, traffic
from app.services import mode as MODE
from app.services import shop
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_web import login, post


def _db(client):
    return client.app.state.database.SessionLocal()


# ---- the registry itself --------------------------------------------------------------------------------
def test_site_registry_groups_the_right_businesses():
    assert BZ.SITE_MEMBERS == {"shop": ("dropship", "pod"), "content": ("affiliate", "ebook")}
    assert set(BZ.SITE_BY_KEY) == {"shop", "content"}


def test_site_biz_keys_resolves_plain_and_merged_values():
    assert BZ._site_biz_keys("") == {"affiliate", "pod", "dropship"}
    assert BZ._site_biz_keys("pod") == {"pod"}
    assert BZ._site_biz_keys("shop") == {"dropship", "pod"}
    assert BZ._site_biz_keys("content") == {"affiliate"}  # ebook has no Products row to filter - it is its own separate catalog
    assert BZ._site_biz_keys("bogus") == {"bogus"}  # falls through like any other single business key (harmless: never ON)


def test_site_keys_for_businesses_maps_back_to_groups():
    assert sorted(BZ.site_keys_for_businesses(["pod"])) == ["shop"]
    assert sorted(BZ.site_keys_for_businesses(["affiliate", "ebook"])) == ["content"]
    assert sorted(BZ.site_keys_for_businesses(["pod", "affiliate"])) == ["content", "shop"]
    assert BZ.site_keys_for_businesses(["nope"]) == []


# ---- product/content filtering --------------------------------------------------------------------------
def test_products_and_config_recognise_shop_and_content(client):
    login(client)
    with _db(client) as db:
        for k in ("affiliate", "pod", "dropship"):
            MODE.set_on(db, k, True)
        conn = Connection(kind="supplier", type="pod_printify", name="Printify test")
        db.add(conn)
        db.flush()
        db.add(Product(store_product_id="POD-1", title="Pod Mug", kind="pod", selling_price=Decimal("12"), supplier_price=Decimal("4"), stock=5,
                        listing_status="listed", supplier_connection_id=conn.id))
        db.add(Product(store_product_id="DS-1", title="Dropship Lamp", kind="dropship", selling_price=Decimal("9"), supplier_price=Decimal("3"), stock=5, listing_status="listed"))
        db.add(Product(store_product_id="AF-1", title="Affiliate Thing", kind="affiliate", selling_price=Decimal("20"), supplier_price=Decimal("0"), stock=1,
                        listing_status="listed", affiliate_url="https://merchant.example/x"))
        db.commit()
    shop._cache.clear()
    names = lambda biz: sorted(p["title"] for p in client.get("/shop/products" + (f"?biz={biz}" if biz else "")).json()["products"])  # noqa: E731
    cfg = lambda biz: client.get("/shop/config" + (f"?biz={biz}" if biz else "")).json()["mode"]  # noqa: E731
    assert names("shop") == sorted(names("pod") + names("dropship")) == ["Dropship Lamp", "Pod Mug"]
    assert names("content") == names("affiliate") == ["Affiliate Thing"]  # ebook isn't a Product row; it has its own /shop/ebooks catalog
    assert cfg("shop") == "dropship" and cfg("content") == "affiliate"  # shop keeps the cart, content stays "Buy at <merchant>"-style


def test_sitemap_and_robots_group_posts_by_merged_site(client):
    login(client)
    with _db(client) as db:
        BZ.set_site(db, "content", "https://content.example.com")
        db.add(Post(slug="a1", biz="affiliate", status="published", title="Affiliate post"))
        db.add(Post(slug="e1", biz="ebook", status="published", title="Ebook post"))
        db.add(Post(slug="d1", biz="dropship", status="published", title="Dropship post"))
        db.commit()
        xml = traffic.sitemap(db, "content")
        assert "a1" in xml and "e1" in xml and "d1" not in xml
    r = client.get("/shop/sitemap.xml?biz=content")
    assert r.status_code == 200 and "a1" in r.text and "e1" in r.text and "d1" not in r.text
    r = client.get("/shop/robots.txt?biz=content")
    assert r.status_code == 200 and "content.example.com" in r.text
    assert client.get("/shop/sitemap.xml?biz=bogus").status_code == 200  # unknown biz falls back to the main shop, never raises


# ---- deploy / domain now key off the merged site, not the business -------------------------------------
def test_deploy_and_domain_routes_reject_business_keys_accept_site_keys(client, monkeypatch):
    from app.services import hostcli
    tok = login(client)
    monkeypatch.setattr(hostcli, "vercel_domain_add", lambda db, d, p: "ok")
    r = client.post("/business/site", data={"csrf_token": tok, "key": "pod", "url": "https://x.example.com"})
    assert r.status_code == 303 and "Galat website" in client.get("/business").text
    r = post(client, "/business/domain", tok, key="ebook", domain="x.example.com")
    assert "Galat website" in client.get("/business").text
    r = client.post("/business/site", data={"csrf_token": tok, "key": "shop", "url": "https://my-shop.example.com"})
    assert r.status_code == 303
    with _db(client) as db:
        assert BZ.site_of(db, "shop") == "https://my-shop.example.com"
    r = post(client, "/business/domain", tok, key="content", domain="content.example.com")
    assert r.status_code == 303
    assert "content.example.com" in client.get("/business").text


def test_site_status_lists_the_two_merged_sites(client):
    login(client)
    with _db(client) as db:
        rows = BZ.site_status(db)
    assert [r["key"] for r in rows] == ["shop", "content"]
    shop_row = next(r for r in rows if r["key"] == "shop")
    content_row = next(r for r in rows if r["key"] == "content")
    assert shop_row["members"] == ["Dropshipping", "Print-on-demand"]
    assert content_row["members"] == ["Affiliate marketing", "Ebook banana + bechna"]
    assert shop_row["project"] == "cheaperdeals-shop" and content_row["project"] == "cheaperdeals-content"


def test_business_page_shows_two_merged_sites_not_four(client):
    login(client)
    html = client.get("/business").text
    assert "Shop website" in html and "Content website" in html
    assert 'name="key" value="shop"' in html and 'name="key" value="content"' in html
    assert html.count('<span class="muted text-xs">Vercel project</span>') == 2  # one deploy panel per merged site, not one per business


def test_dedicated_site_files_for_merged_sites():
    shop_f = {f["file"]: f["data"] for f in hosting.site_files("https://api.example.com", "shop")}
    content_f = {f["file"]: f["data"] for f in hosting.site_files("https://api.example.com", "content")}
    assert 'window.SHOP_BIZ = "shop";' in shop_f["config.js"]
    assert 'window.SHOP_BIZ = "content";' in content_f["config.js"]
    assert content_f["index.html"] == shop_f["index.html"]  # both keep the normal multi-product index (unlike the lone "ebook" site)
    assert 'id="ebooksb"' in content_f["index.html"]  # the nav link is always in the markup; app.js shows/hides it by SHOP_BIZ


# ---- storefront front-end wiring (no server needed) -----------------------------------------------------
def test_storefront_nav_links_to_ebooks_conditionally():
    idx = open("api/app/storefront/index.html", encoding="utf-8").read()
    assert 'id="ebooksb"' in idx and 'href="/ebooks.html"' in idx
    js = open("api/app/storefront/app.js", encoding="utf-8").read()
    assert "BIZ_RAW" in js and "#ebooksb" in js and '"content"' in js
    eb = open("api/app/storefront/ebooks.html", encoding="utf-8").read()
    assert 'id="back"' in eb and 'SHOP_BIZ === "content"' in eb
