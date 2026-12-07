"""Quick Links page (v24.20): Vishal's "har chij ka reference button" ask. Pure read: nothing is saved by this
page, it only reads settings other pages already write and a static reference catalog."""
from __future__ import annotations

from app.services import settings_service as S
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_web import login


def test_needs_login(client):
    assert client.get("/links").status_code == 303


def test_nothing_deployed_yet_falls_back_to_generic_dashboards(client):
    login(client)
    html = client.get("/links").text
    # No host_render_url/host_vercel_url/host_repo saved in a fresh test DB - every "apna setup" row must still
    # give a real, clickable URL (the provider's own generic dashboard/signup), never a dead or blank button.
    assert "https://dashboard.render.com" in html
    assert "https://vercel.com/dashboard" in html
    assert "https://github.com" in html
    assert "https://console.neon.tech" in html
    assert html.count("Dashboard</span>") >= 4  # the fallback chip label, not "Tumhara"


def test_shows_actual_deployed_urls_once_configured(client):
    tok = login(client)
    db = client.app.state.database.SessionLocal()
    S.set_value(db, "host_render_url", "https://my-backend.onrender.com")
    S.set_value(db, "host_vercel_url", "https://my-shop.vercel.app")
    S.set_value(db, "host_repo", "https://github.com/vishal/aio")
    S.set_value(db, "ai_base_url", "https://api.groq.com/openai/v1")
    db.commit()
    db.close()
    html = client.get("/links").text
    assert "https://my-backend.onrender.com" in html
    assert "https://my-shop.vercel.app" in html
    assert "https://github.com/vishal/aio" in html
    assert "https://api.groq.com/openai/v1" in html
    assert "Tumhara</span>" in html  # at least one row now shows the "this is yours" chip, not just the fallback
    assert tok  # login token obtained successfully (sanity)


def test_shows_business_site_urls_when_set(client):
    login(client)
    db = client.app.state.database.SessionLocal()
    S.set_value(db, "biz_shop_site", "https://my-shop-site.vercel.app")
    S.set_value(db, "biz_content_site", "https://my-content-site.vercel.app")
    db.commit()
    db.close()
    html = client.get("/links").text
    assert "https://my-shop-site.vercel.app" in html and "https://my-content-site.vercel.app" in html
    assert "Shop website" in html and "Content website" in html


def test_reference_catalog_has_free_api_key_pages_with_hinglish_description(client):
    login(client)
    html = client.get("/links").text
    # AI model providers with free tiers
    for name, url in [("Groq Cloud", "https://console.groq.com/keys"), ("Google AI Studio (Gemini)", "https://aistudio.google.com/apikey"),
                       ("OpenRouter", "https://openrouter.ai/keys"), ("Mistral AI (La Plateforme)", "https://console.mistral.ai/api-keys"),
                       ("Cerebras Cloud", "https://cloud.cerebras.ai"), ("Together AI", "https://api.together.ai/settings/projects/~current/api-keys")]:
        assert name in html and url in html
    # Supplier / POD / affiliate / ebook / payment / email / trending
    assert "CJ Dropshipping" in html and "https://cjdropshipping.com" in html
    assert "Printful" in html and "Printify" in html
    assert 'href="/programs"' in html
    assert "Gumroad" in html and "gumroad.com/settings/advanced" in html
    assert "Razorpay" in html and "dashboard.razorpay.com/app/keys" in html
    assert "Gmail App Password" in html and "myaccount.google.com/apppasswords" in html
    assert "YouTube Data API v3" in html and "youtube.googleapis.com" in html
    # Every reference row with an external (non-"/") URL opens in a new tab, not the admin's own tab
    assert html.count('target="_blank" rel="noopener"') >= 15


def test_links_appears_in_main_nav(client):
    login(client)
    html = client.get("/").text
    assert 'href="/links"' in html and "Quick Links" in html
