"""v24.45: shop is public at '/', the admin panel is invisible (404) until the secret link is opened once."""
import pytest
from fastapi.testclient import TestClient

from app import gate
from app.config import Config
from app.main import create_app
from tests.conftest import db_url_for

KEY = "i" * 32


@pytest.fixture
def gc(tmp_path):
    cfg = Config(app_env="test", database_url=db_url_for(tmp_path, "g"), secret_key="s" * 32, internal_api_key=KEY, admin_username="admin",
                 admin_password="correct horse", timezone="UTC", private_gate=True, admin_gate="")
    app = create_app(cfg)
    app.state.database.drop_all()
    with TestClient(app, follow_redirects=False) as c:
        c.slug = gate.slug_for(KEY)
        yield c
    app.state.database.drop_all()
    app.state.database.engine.dispose()


def test_slug_is_stable_short_and_not_the_key():
    s = gate.slug_for(KEY)
    assert s == gate.slug_for(KEY) and len(s) == 14 and KEY not in s and s != gate.slug_for("j" * 32)
    assert gate.slug_for(KEY, "my-own-secret-1") == "my-own-secret-1" and gate.slug_for(KEY, "x") == s  # too short an own slug is ignored


def test_public_visitor_sees_the_shop_and_nothing_else(gc):
    r = gc.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"] and "tailwind.css" in r.text
    for p in ("/app.js", "/config.js", "/privacy.html", "/ebooks.html", "/tailwind.css", "/ping", "/health"):
        assert gc.get(p).status_code == 200, p
    for p in ("/login", "/orders", "/settings", "/keys", "/coder", "/mcp", "/diagnostics", "/docs", "/openapi.json", "/products", "/anything"):
        r = gc.get(p)
        assert r.status_code == 404 and "login" not in r.text.lower() and r.headers.get("x-robots-tag") == "noindex, nofollow", p
    assert gc.post("/login", data={"username": "admin", "password": "correct horse"}).status_code == 404  # cannot even try a password


def test_shop_api_works_same_origin_under_api_prefix(gc):
    assert gc.get("/api/ping").text == "ok"
    assert gc.get("/api/shop/config").status_code == 200
    assert gc.get("/shop/products").status_code == 200
    assert gc.get("/robots.txt").status_code == 200 and gc.get("/sitemap.xml").status_code == 200


def test_secret_link_opens_login_then_panel_works(gc):
    r = gc.get("/" + gc.slug)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    ck = r.headers["set-cookie"]
    assert "HttpOnly" in ck and "SameSite=Strict" in ck and "cd_gate=" in ck
    assert "login" in gc.get("/login").text.lower() or gc.get("/login").status_code == 200
    assert gc.post("/login", data={"username": "admin", "password": "correct horse"}).status_code == 303
    assert gc.get("/orders").status_code == 200 and gc.get("/").status_code == 200  # dashboard for the owner
    assert "no-store" in gc.get("/orders").headers["cache-control"]
    assert "tailwind.css" in gc.get("/store").text  # owner can still see the shop


def test_wrong_slug_or_forged_cookie_gets_nothing(gc):
    assert gc.get("/" + gc.slug[:-1] + "x").status_code == 404
    gc.cookies.set("cd_gate", "a" * 40)
    assert gc.get("/login").status_code == 404
    gc.cookies.set("cd_gate", gate.cookie_value("wrong-secret-key-wrong-secret-key", gc.slug))
    assert gc.get("/login").status_code == 404


def test_machine_endpoints_keep_their_own_protection(gc):
    assert gc.get("/internal/engine/status").status_code in (401, 403)  # reaches the app, which asks for the key
    assert gc.post("/webhooks/woocommerce", content=b"{}").status_code != 404  # reaches the app (signature check is its own)
    assert gc.get("/mcpapi/").status_code in (401, 404)


def test_gate_is_off_by_default_on_a_pc(tmp_path, monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("PRIVATE_GATE", raising=False)
    assert Config(app_env="test", database_url="sqlite://", secret_key="s" * 32, internal_api_key=KEY, admin_password="x" * 12).private_gate is False
    monkeypatch.setenv("RENDER", "true")
    assert Config(app_env="test", database_url="sqlite://", secret_key="s" * 32, internal_api_key=KEY, admin_password="x" * 12).private_gate is True
    monkeypatch.setenv("PRIVATE_GATE", "0")
    assert Config(app_env="test", database_url="sqlite://", secret_key="s" * 32, internal_api_key=KEY, admin_password="x" * 12).private_gate is False


def test_ai_gateway_address_is_reachable_with_its_token_even_behind_the_gate(gc):
    from app.services import aigw
    with gc.app.state.database.SessionLocal() as db:
        tok = aigw.token(db)
    assert gc.get("/aiapi/v1/models", headers={"Authorization": "Bearer " + tok}).status_code == 200  # public prefix: no admin cookie needed
    assert gc.get("/aiapi/v1/models").status_code == 404 and gc.get("/aigateway").status_code == 404  # the admin page stays hidden
