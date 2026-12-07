"""v21 ebook business + v22 dropship browser agent (CAPTCHA detect / pause / notify / resume) + per-business website deploy.
Everything runs against fakes: no real payment gateway, AI model, Obscura, Vercel or supplier site was contacted."""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import re
import threading
from decimal import Decimal

import httpx
import pytest

from app.adapters.telegram import MemoryNotifier
from app.models import Alert, BrowserTask, Ebook, EbookOrder, Product
from app.services import browser_agent as BA
from app.services import business as BZ
from app.services import ebook_agent, ebook_shop as ES, ebook_writer as W
from app.services import hosting, obscura
from app.services import mode as MODE
from app.services import settings_service as S
from app.services import shop, shopcfg
from app.services.job_runner import run_job
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_web import login, post


@pytest.fixture(autouse=True)
def fresh():
    shop._hits.clear()
    shop._cache.clear()
    yield
    BA.drop_session()
    BA.FACTORY = lambda db: obscura.open_cdp(db)
    shopcfg.HTTP = None


def _db(client):
    return client.app.state.database.SessionLocal()


def _fake_ai(monkeypatch, words=220, plan=None):
    from app.services import assistant
    monkeypatch.setattr(assistant, "configured", lambda db: True)
    monkeypatch.setattr(assistant, "config", lambda db: {"base_url": "x", "model": "m"})
    plan = plan or {"title": "Weeknight Dinners In 30 Minutes", "subtitle": "Simple plans", "description": "A short practical guide.", "chapters": ["Plan", "Shop", "Cook", "Store"]}

    def fake(c, system, history, message, rotate=False):
        if "Plan a short practical ebook" in message:
            return "Here you go:\n" + json.dumps(plan)
        return ("word " * words).strip()
    monkeypatch.setattr(assistant, "call_model", fake)


# ====================================== ebook: writer ======================================
def test_pdf_planner_and_cover_are_real_files():
    pdf, pages = W.build_pdf("A Book", "Sub", [("One", "Para one.\n\n- a\n- b\n\n## Sub\nText **bold** and *it*"), ("Two", "More text here")], "Me")
    assert pdf.startswith(b"%PDF") and pages >= 4  # title, contents, two chapters
    for kind in W.PLANNERS:
        p, n, title, sub = W.planner_pdf(kind, "fitness")
        assert p.startswith(b"%PDF") and n >= 2 and "Fitness" in title and sub
    from PIL import Image
    im = Image.open(io.BytesIO(W.cover_png("Deep Work Habits For Busy People", "A calm guide")))
    assert im.size == (1200, 1800)


def test_titles_with_brands_or_odd_characters_are_refused(client):
    login(client)
    with _db(client) as db:
        for bad in ("Nike Secrets", "Harry Potter Cooking", "ab", "<script>alert(1)</script>", ""):
            with pytest.raises(ValueError):
                W.save(db, title=bad, subtitle="", niche="x", description="d", chapters=[("a", "text " * 200)])
        e = W.save(db, title="Calm Mornings: A Simple Guide", subtitle="", niche="x", description="d", chapters=[("a", "text " * 200)])
        assert e.status == "draft" and e.pdf.startswith(b"%PDF") and e.cover[:4] == b"\x89PNG" and e.sample


def test_ai_book_needs_a_model_and_rejects_thin_chapters(client, monkeypatch):
    login(client)
    with _db(client) as db:
        with pytest.raises(W.WriterError, match="AI model nahi jura"):
            W.ai_book(db, "Topic", "money")
        _fake_ai(monkeypatch, words=220)
        b = W.ai_book(db, "Weeknight Dinners", "cooking")
        assert len(b["chapters"]) == 4 and b["title"].startswith("Weeknight")
        _fake_ai(monkeypatch, words=20)
        with pytest.raises(W.WriterError, match="bahut chhota"):
            W.ai_book(db, "Weeknight Dinners", "cooking")
        _fake_ai(monkeypatch, plan={"title": "Nike Growth Hacks", "chapters": ["a", "b", "c"]})
        with pytest.raises(W.WriterError):
            W.ai_book(db, "x", "y")


def test_own_text_splits_into_chapters(client):
    login(client)
    with _db(client) as db:
        body = "# First\n" + "alpha beta gamma. " * 60 + "\n\n# Second\n" + "delta epsilon. " * 60
        e = W.from_text(db, "My Own Guide", "money", body)
        assert json.loads(e.outline_json) == ["First", "Second"] and e.source == "upload" and e.status == "draft"
        with pytest.raises(ValueError):
            W.from_text(db, "Tiny", "money", "too short")


# ====================================== ebook: agent ======================================
def test_ebook_agent_makes_planners_without_ai_and_drafts_until_approved(client):
    login(client)
    rt, database = client.app.state.rt, client.app.state.database
    with database.SessionLocal() as db:
        S.set_value(db, "ebook_niches", "fitness")
        S.set_value(db, "ebook_daily", "2")
        db.commit()
        assert run_job(db, rt, "ebook_run", trigger="manual").get("skipped") == "business off"  # ebook starts OFF
        MODE.set_on(db, "ebook", True)
        res = run_job(db, rt, "ebook_run", trigger="manual")
        db.commit()
        assert res["made"] == 1 and res["listed"] == 0
        e = db.query(Ebook).one()
        assert e.source == "planner" and e.status == "draft"
        assert run_job(db, rt, "ebook_run", trigger="manual")["made"] == 1
        assert run_job(db, rt, "ebook_run", trigger="manual")["skipped"] == "aaj ki limit poori"
        assert db.query(Ebook).count() == 2


def test_ebook_agent_with_ai_and_autolist(client, monkeypatch):
    login(client)
    rt, database = client.app.state.rt, client.app.state.database
    _fake_ai(monkeypatch)
    with database.SessionLocal() as db:
        MODE.set_on(db, "ebook", True)
        S.set_value(db, "ebook_niches", "cooking")
        S.set_value(db, "ebook_autolist", "true")
        db.commit()
        res = ebook_agent.run(db, rt, rt.cfg)
        db.commit()
        assert res["made"] == 1 and res["listed"] == 1
        e = db.query(Ebook).one()
        assert e.source == "ai" and e.status == "listed" and e.price_usd == Decimal("9.00") and e.pages >= 5


def test_ebook_agent_reports_ai_trouble_instead_of_crashing(client, monkeypatch):
    login(client)
    rt, database = client.app.state.rt, client.app.state.database
    _fake_ai(monkeypatch, words=10)
    with database.SessionLocal() as db:
        MODE.set_on(db, "ebook", True)
        res = ebook_agent.run(db, rt, rt.cfg)
        assert res["made"] == 0 and "bahut chhota" in res["error"] and db.query(Ebook).count() == 0


# ====================================== ebook: shop, payment, delivery ======================================
def _listed_ebook(client, price="9.00"):
    with _db(client) as db:
        MODE.set_on(db, "ebook", True)
        e = W.make_planner(db, "habit", "fitness")
        e.status, e.price_usd = "listed", Decimal(price)
        db.commit()
        shop._cache.clear()
        return e.token, e.id


def test_public_list_is_empty_while_ebook_is_off_then_shows_listed_books(client):
    token, _ = _listed_ebook(client)
    with _db(client) as db:
        MODE.set_on(db, "ebook", False)
        db.commit()
    j = client.get("/shop/ebooks").json()
    assert j["items"] == [] and j["config"]["open"] is False
    assert client.get(f"/shop/ebooks/{token}/cover.png").status_code == 404
    with _db(client) as db:
        MODE.set_on(db, "ebook", True)
        db.commit()
    j = client.get("/shop/ebooks").json()
    assert j["config"]["open"] and len(j["items"]) == 1
    it = j["items"][0]
    assert it["token"] == token and it["price_usd"] == "9.00"
    assert "pdf" not in it and "id" not in it  # the file itself and internal ids never go out
    assert client.get(f"/shop/ebooks/{token}/cover.png").headers["content-type"] == "image/png"


def test_manual_order_unlocks_download_only_after_mark_paid(client):
    token, eid = _listed_ebook(client)
    r = client.post("/shop/ebook/orders", json={"ebook": token, "email": "buyer@example.com", "name": "Buyer", "method": "manual"})
    assert r.status_code == 201, r.text
    o = r.json()
    assert o["number"].startswith("E") and o["method"] == "manual"
    assert client.get(f"/shop/ebook/download/{o['token']}").status_code == 404  # not paid yet
    assert client.get(f"/shop/ebook/orders/{o['token']}").json() == {"number": o["number"], "status": "pending"}
    tok = login(client)
    with _db(client) as db:
        oid = db.query(EbookOrder).one().id
    assert post(client, f"/ebook/order/{oid}/paid", tok).status_code == 303
    st = client.get(f"/shop/ebook/orders/{o['token']}").json()
    assert st["status"] == "paid" and st["download"].endswith(o["token"])
    d = client.get(f"/shop/ebook/download/{o['token']}")
    assert d.status_code == 200 and d.content.startswith(b"%PDF") and "attachment" in d.headers["content-disposition"] and d.headers["cache-control"] == "private, no-store"
    with _db(client) as db:
        assert db.get(Ebook, eid).sales == 1 and db.query(EbookOrder).one().downloads == 1
    post(client, f"/ebook/order/{oid}/paid", tok)  # pressed twice: still one sale
    with _db(client) as db:
        assert db.get(Ebook, eid).sales == 1


def test_download_limit_and_unknown_tokens(client):
    token, _ = _listed_ebook(client)
    o = client.post("/shop/ebook/orders", json={"ebook": token, "email": "buyer@example.com", "method": "manual"}).json()
    with _db(client) as db:
        ES.mark_paid(db, db.query(EbookOrder).one(), by="manual")
        db.commit()
    assert client.get("/shop/ebook/download/not-a-token").status_code == 404
    with _db(client) as db:
        db.query(EbookOrder).one().downloads = ES.MAX_DOWNLOADS
        db.commit()
    assert client.get(f"/shop/ebook/download/{o['token']}").status_code == 404


def test_order_validation(client):
    token, _ = _listed_ebook(client)
    assert client.post("/shop/ebook/orders", json={"ebook": token, "email": "nope"}).status_code == 422
    assert client.post("/shop/ebook/orders", json={"ebook": "unknown", "email": "a@b.co"}).status_code == 422
    assert client.post("/shop/ebook/orders", json={}).status_code == 422
    with _db(client) as db:
        MODE.set_on(db, "ebook", False)
        db.commit()
    assert client.post("/shop/ebook/orders", json={"ebook": token, "email": "a@b.co"}).status_code == 422


def test_price_is_taken_from_the_server_in_the_chosen_currency(client):
    token, _ = _listed_ebook(client, price="10.00")
    tok = login(client)
    post(client, "/website/settings", tok, method_upi="on", method_manual="on", upi_vpa="shop@upi", upi_name="Shop", shop_currency="USD", shop_currencies="USD,INR", shop_ship_flat="4.99",
         shop_free_over="35", shop_countries="IN,US", shop_on="on")
    r = client.post("/shop/ebook/orders", json={"ebook": token, "email": "a@b.co", "method": "upi", "currency": "INR", "price": "0.01", "total": "1"})
    assert r.status_code == 201, r.text
    j = r.json()
    assert j["currency"] == "INR" and Decimal(j["total"]) > Decimal("100") and "upi://pay?" in j["pay"]["link"] and "am=" + j["total"] in j["pay"]["link"]
    u = client.post(f"/shop/ebook/orders/{j['token']}/utr", json={"utr": "123456789012"})
    assert u.status_code == 200
    assert client.get(f"/shop/ebook/download/{j['token']}").status_code == 404  # a typed UTR never unlocks the file
    assert client.post(f"/shop/ebook/orders/{j['token']}/utr", json={"utr": "12"}).status_code == 422


def _razorpay(client, tok):
    post(client, "/website/settings", tok, method_razorpay="on", method_manual="on", razorpay_key_id="rzp_test_abc", razorpay_key_secret="SECRET123", razorpay_webhook_secret="WHSEC",
         shop_currency="USD", shop_currencies="USD,INR", shop_ship_flat="4.99", shop_free_over="35", shop_countries="IN,US", shop_on="on")


def test_razorpay_verify_checks_the_signature(client):
    token, _ = _listed_ebook(client)
    tok = login(client)
    _razorpay(client, tok)
    shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"id": "order_EB1"})))
    j = client.post("/shop/ebook/orders", json={"ebook": token, "email": "a@b.co", "method": "razorpay", "currency": "INR"}).json()
    assert j["pay"]["order_id"] == "order_EB1" and j["pay"]["amount"] == int(Decimal(j["total"]) * 100)
    bad = client.post(f"/shop/ebook/orders/{j['token']}/verify", json={"razorpay_order_id": "order_EB1", "razorpay_payment_id": "pay_1", "razorpay_signature": "forged"})
    assert bad.status_code == 400
    assert client.get(f"/shop/ebook/download/{j['token']}").status_code == 404
    sig = hmac.new(b"SECRET123", b"order_EB1|pay_1", hashlib.sha256).hexdigest()
    ok = client.post(f"/shop/ebook/orders/{j['token']}/verify", json={"razorpay_order_id": "order_EB1", "razorpay_payment_id": "pay_1", "razorpay_signature": sig})
    assert ok.status_code == 200 and ok.json()["status"] == "paid"
    assert client.get(f"/shop/ebook/download/{j['token']}").status_code == 200


def test_razorpay_webhook_pays_ebook_orders_and_checks_the_amount(client):
    token, _ = _listed_ebook(client)
    tok = login(client)
    _razorpay(client, tok)
    shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"id": "order_EBW"})))
    j = client.post("/shop/ebook/orders", json={"ebook": token, "email": "a@b.co", "method": "razorpay", "currency": "INR"}).json()
    paise = int(Decimal(j["total"]) * 100)

    def send(amount, sig=None):
        raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_9", "order_id": "order_EBW", "amount": amount}}}}).encode()
        return client.post("/shop/razorpay/webhook", content=raw, headers={"x-razorpay-signature": sig or hmac.new(b"WHSEC", raw, hashlib.sha256).hexdigest()})
    assert send(paise, "bad").status_code == 401
    assert send(100).json()["ignored"] == "amount mismatch"
    assert client.get(f"/shop/ebook/orders/{j['token']}").json()["status"] == "pending"
    assert send(paise).json()["ok"]
    assert client.get(f"/shop/ebook/orders/{j['token']}").json()["status"] == "paid"
    send(paise)  # a retry changes nothing
    with _db(client) as db:
        assert db.query(Ebook).one().sales == 1


def test_refund_closes_the_download(client):
    token, _ = _listed_ebook(client)
    o = client.post("/shop/ebook/orders", json={"ebook": token, "email": "a@b.co", "method": "manual"}).json()
    tok = login(client)
    with _db(client) as db:
        oid = db.query(EbookOrder).one().id
    post(client, f"/ebook/order/{oid}/paid", tok)
    assert client.get(f"/shop/ebook/download/{o['token']}").status_code == 200
    post(client, f"/ebook/order/{oid}/refund", tok)
    assert client.get(f"/shop/ebook/download/{o['token']}").status_code == 404
    with _db(client) as db:
        assert db.query(EbookOrder).one().status == "refunded" and db.query(Ebook).one().sales == 0


def test_paid_email_carries_the_download_link(client, monkeypatch):
    token, _ = _listed_ebook(client)
    sent = []
    from app.services import mailer
    monkeypatch.setattr(mailer, "configured", lambda db: True)
    monkeypatch.setattr(mailer, "customer_enabled", lambda db: True)
    monkeypatch.setattr(mailer, "send_logged", lambda db, to, subject, body, by="you": sent.append((to, subject, body)) or (True, "ok"))
    client.post("/shop/ebook/orders", json={"ebook": token, "email": "buyer@example.com", "method": "manual"})
    with _db(client) as db:
        S.set_value(db, "biz_ebook_site", "https://books.example.app")
        o = db.query(EbookOrder).one()
        ES.mark_paid(db, o, by="manual")
        assert sent and sent[0][0] == "buyer@example.com" and f"https://books.example.app/api/shop/ebook/download/{o.token}" in sent[0][2]


# ====================================== ebook: admin pages ======================================
def test_ebook_admin_flow(client):
    tok = login(client)
    html = client.get("/ebook").text
    assert "Ebook business" in html and "OFF" in html
    assert post(client, "/ebook/make", tok, kind="planner", niche="money", planner="budget").status_code == 303
    body = "# One\n" + "alpha beta gamma. " * 60 + "\n\n# Two\n" + "delta epsilon. " * 60
    assert post(client, "/ebook/text", tok, title="Money Basics", niche="money", text=body).status_code == 303
    r = client.post("/ebook/upload", data={"csrf_token": tok, "title": "Mine", "niche": "x", "price": "7"}, files={"file": ("a.pdf", W.build_pdf("T", "", [("c", "x " * 300)])[0], "application/pdf")})
    assert r.status_code == 303
    bad = client.post("/ebook/upload", data={"csrf_token": tok, "title": "Fake File"}, files={"file": ("a.pdf", b"not a pdf", "application/pdf")})
    assert bad.status_code == 303
    with _db(client) as db:
        books = db.query(Ebook).order_by(Ebook.id).all()
        assert [b.source for b in books] == ["planner", "upload", "upload"] and all(b.status == "draft" for b in books)
        assert books[2].price_usd == Decimal("7.00")
        a, b = books[0].id, books[1].id
    assert client.get(f"/ebook/pdf/{a}.pdf").content.startswith(b"%PDF") and client.get(f"/ebook/cover/{a}.png").content[:4] == b"\x89PNG"
    post(client, f"/ebook/{a}/status", tok, status="listed")
    post(client, f"/ebook/{a}/price", tok, price="12.5")
    post(client, f"/ebook/{a}/price", tok, price="0.01")  # out of range: ignored
    with _db(client) as db:
        assert db.get(Ebook, a).status == "listed" and db.get(Ebook, a).price_usd == Decimal("12.50")
    post(client, "/ebook/settings", tok, niches="Money, Fitness", daily="3", price="11", price_planner="4", autolist="1")
    with _db(client) as db:
        c = W.config(db)
        assert c["niches"] == ["money", "fitness"] and c["daily"] == 3 and c["autolist"] and c["price"] == "11.00"
    post(client, f"/ebook/{b}/delete", tok)
    with _db(client) as db:
        assert db.get(Ebook, b) is None


def test_sold_ebooks_are_hidden_not_deleted(client):
    token, eid = _listed_ebook(client)
    client.post("/shop/ebook/orders", json={"ebook": token, "email": "a@b.co", "method": "manual"})
    tok = login(client)
    with _db(client) as db:
        ES.mark_paid(db, db.query(EbookOrder).one(), by="manual")
        db.commit()
    post(client, f"/ebook/{eid}/delete", tok)
    with _db(client) as db:
        e = db.get(Ebook, eid)
        assert e is not None and e.status == "hidden"


def test_switchboard_runs_the_ebook_business(client):
    tok = login(client)
    client.get("/business")
    r = client.post("/business/toggle?key=ebook", data={"on": "1"}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 303
    with _db(client) as db:
        assert MODE.is_on(db, "ebook") and BZ.BY_KEY["ebook"].built
        row = next(x for x in BZ.status(db) if x["key"] == "ebook")
        assert dict(row["stats"])["Ebooks"] == 0
    assert 'href="/ebook"' in client.get("/").text  # menu appears only when ebook is ON


# ====================================== browser: CAPTCHA detection ======================================
RECAPTCHA = '<html><head><title>Verify</title></head><body><form><div class="g-recaptcha" data-sitekey="k"></div></form><script src="https://www.google.com/recaptcha/api.js"></script></body></html>'
CLOUDFLARE = "<html><head><title>Just a moment...</title></head><body><h1>Checking your browser before accessing example.com</h1></body></html>"
PRODUCT = """<html><head><title>Desk Lamp - Shop</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product","name":"Desk Lamp","image":["//cdn.example.com/lamp.jpg"],"description":"A <b>bright</b> lamp.",
"offers":{"@type":"Offer","price":"1,299.50","priceCurrency":"INR","availability":"https://schema.org/InStock"}}</script>
<script src="https://www.google.com/recaptcha/api.js"></script></head><body><h1>Desk Lamp</h1>""" + "<p>words</p>" * 50 + "</body></html>"


def test_detect_captcha_flags_walls_and_leaves_normal_pages_alone():
    assert BA.detect_captcha(RECAPTCHA, "Verify") == "recaptcha"
    assert BA.detect_captcha('<iframe src="https://hcaptcha.com/x"></iframe>', "") == "hcaptcha"
    assert BA.detect_captcha('<div class="cf-turnstile"></div>', "") == "turnstile"
    assert BA.detect_captcha(CLOUDFLARE, "Just a moment...") == "bot-wall"
    assert BA.detect_captcha("<html><body>We detected unusual traffic from your computer network. Please verify you are human.</body></html>", "Sorry") == "bot-wall"
    assert BA.detect_captcha(PRODUCT, "Desk Lamp - Shop") == ""  # a real product page that merely loads the reCAPTCHA script is not a wall
    assert BA.detect_captcha("<html><body><p>Hello</p></body></html>", "Hello") == ""
    assert BA.detect_captcha("", "") == ""


def test_extract_product_reads_json_ld_then_open_graph():
    p = BA.extract_product(PRODUCT, "https://shop.example.com/lamp")
    assert p["title"] == "Desk Lamp" and p["price"] == Decimal("1299.50") and p["currency"] == "INR" and p["image"] == "https://cdn.example.com/lamp.jpg"
    assert p["description"] == "A bright lamp." and p["in_stock"] is True
    og = '<html><head><title>x</title><meta property="og:title" content="Mug &amp; Saucer"><meta property="og:image" content="/img/m.png"><meta property="product:price:amount" content="14.99"><meta property="product:price:currency" content="USD"></head></html>'
    q = BA.extract_product(og, "https://shop.example.com/m")
    assert q["title"] == "Mug & Saucer" and q["price"] == Decimal("14.99") and q["image"] == "https://shop.example.com/img/m.png"
    sold = PRODUCT.replace("InStock", "OutOfStock")
    assert BA.extract_product(sold, "https://s.com/x")["in_stock"] is False
    none = BA.extract_product("<html><title>Nothing</title></html>", "https://s.com")
    assert none["price"] is None


def test_add_urls_rejects_local_and_duplicate_links(client):
    login(client)
    with _db(client) as db:
        a, s = BA.add_urls(db, "https://shop.example.com/a\nhttp://localhost/x\nftp://x.com/y\nnot a url\nhttp://127.0.0.1/z\nhttps://shop.example.com/a\n\nhttps://shop.example.com/b")
        assert (a, s) == (2, 5)
        db.commit()
        assert BA.add_urls(db, "https://shop.example.com/b") == (0, 1)


# ====================================== browser: agent ======================================
class FakePage:
    """A stand-in for the CDP tab: pages is {url: html}. Tests mutate it to 'solve' a CAPTCHA."""

    def __init__(self, pages):
        self.pages, self.cur, self.gotos, self.clicks, self.typed, self.closed = pages, "about:blank", [], [], [], False
        self.values = {}

    def goto(self, url, wait=25.0):
        self.cur = url
        self.gotos.append(url)

    def html(self):
        return self.pages.get(self.cur, "<html><body></body></html>")

    def title(self):
        m = re.search(r"<title>(.*?)</title>", self.html(), re.S)
        return m.group(1) if m else ""

    def url(self):
        return self.cur

    def evaluate(self, expr):
        sel = re.search(r'querySelector\(("(?:[^"\\]|\\.)*")\)', expr)
        sel = json.loads(sel.group(1)) if sel else ""
        if "e.click()" in expr:
            self.clicks.append(sel)
            return sel in self.values
        if "innerText" in expr:
            return self.values.get(sel)
        return True

    def screenshot(self):
        return b"\x89PNG\r\n\x1a\nfake"

    def click_at(self, x, y):
        self.clicks.append((x, y))

    def type_text(self, t):
        self.typed.append(t)

    def press(self, k):
        self.typed.append("<" + k + ">")

    def close(self):
        self.closed = True


def _browser_on(client, page, **settings):
    BA.FACTORY = lambda db: page
    rt = client.app.state.rt
    rt.notifier = MemoryNotifier()
    with _db(client) as db:
        MODE.set_on(db, "dropship", True)
        S.set_value(db, "browser_on", "true")
        S.set_value(db, "browser_markup", "100")
        S.set_value(db, "price_ending", "")
        for k, v in settings.items():
            S.set_value(db, k, v)
        db.commit()
    return rt


def test_agent_reads_a_product_page_into_a_draft(client):
    login(client)
    page = FakePage({"https://shop.example.com/lamp": PRODUCT})
    rt = _browser_on(client, page)
    with _db(client) as db:
        BA.add_urls(db, "https://shop.example.com/lamp")
        db.commit()
        res = run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        assert res["done"] == 1 and res["errors"] == 0, res
        t = db.query(BrowserTask).one()
        assert t.status == "done" and t.product_id
        p = db.get(Product, t.product_id)
        assert p.title == "Desk Lamp" and p.supplier_price == Decimal("1299.50") and p.selling_price == Decimal("2599.00")
        assert p.listing_status == "draft" and p.source == "browser" and p.image_url == "https://cdn.example.com/lamp.jpg" and p.supplier_product_id == "https://shop.example.com/lamp"
        assert shop.products(db) == []  # a draft is never on the website until you list it
        run_job(db, rt, "browser_run", trigger="manual")  # nothing queued: nothing happens
        assert db.query(Product).count() == 1


def test_agent_is_off_until_switched_on_and_follows_the_dropship_switch(client):
    login(client)
    rt = client.app.state.rt
    with _db(client) as db:
        MODE.set_on(db, "dropship", True)
        assert BA.run(db, rt, rt.cfg).get("off")
        MODE.set_on(db, "dropship", False)
        assert run_job(db, rt, "browser_run", trigger="manual").get("skipped") == "business off"


def test_captcha_pauses_notifies_waits_for_the_human_and_resumes_on_the_same_page(client):
    tok = login(client)
    url = "https://shop.example.com/lamp"
    page = FakePage({url: RECAPTCHA, "https://shop.example.com/other": PRODUCT})
    rt = _browser_on(client, page)
    with _db(client) as db:
        BA.add_urls(db, f"{url}\nhttps://shop.example.com/other")
        db.commit()
        res = run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        assert res["waiting"] == 1 and res["done"] == 0
        t = db.query(BrowserTask).order_by(BrowserTask.id).first()
        assert t.status == "needs_human" and t.captcha_kind == "recaptcha"
        assert any("CAPTCHA" in m and "/browser" in m for m in rt.notifier.sent), rt.notifier.sent  # Telegram gets the message with the page link
        assert db.query(Alert).filter(Alert.source == "browser").count() == 1
        second = db.query(BrowserTask).order_by(BrowserTask.id).all()[1]
        assert second.status == "queued"  # the second page was not touched: the single tab stays where it is for the human
        assert run_job(db, rt, "browser_run", trigger="manual")["waiting"] == 1
        assert page.gotos == [url]
        assert db.query(Product).count() == 0
    # the live view works while waiting
    assert client.get("/browser").status_code == 200 and "Live view" in client.get("/browser").text and "Solved, continue" in client.get("/browser").text
    assert client.get("/browser/live.png").content.startswith(b"\x89PNG")
    h = {"X-CSRF-Token": tok}
    assert client.post("/browser/live/click", json={"fx": 0.5, "fy": 0.25}, headers=h).status_code == 200 and page.clicks[-1] == (640.0, 200.0)
    assert client.post("/browser/live/click", json={"fx": 2, "fy": 0}, headers=h).status_code == 422
    assert client.post("/browser/live/type", json={"text": "hello", "key": "Enter"}, headers=h).status_code == 200 and page.typed == ["hello", "<Enter>"]
    assert client.post("/browser/live/click", json={"fx": 0.1, "fy": 0.1}).status_code == 403  # no CSRF token: refused
    # the person solves it in the Live view: the same page now shows the product
    page.pages[url] = PRODUCT
    with _db(client) as db:
        tid = db.query(BrowserTask).order_by(BrowserTask.id).first().id
    assert post(client, f"/browser/task/{tid}/resume", tok).status_code == 303
    with _db(client) as db:
        res = run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        assert res["done"] == 2 and res["waiting"] == 0, res
        assert page.gotos == [url, "https://shop.example.com/other"]  # the resumed task did NOT reload the page it was solved on
        assert {t.status for t in db.query(BrowserTask).all()} == {"done"} and db.query(Product).count() == 2


def test_still_walled_after_resume_goes_back_to_waiting(client):
    tok = login(client)
    url = "https://shop.example.com/lamp"
    page = FakePage({url: CLOUDFLARE})
    rt = _browser_on(client, page)
    with _db(client) as db:
        BA.add_urls(db, url)
        db.commit()
        run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        tid = db.query(BrowserTask).one().id
    post(client, f"/browser/task/{tid}/resume", tok)
    with _db(client) as db:
        res = run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        assert res["waiting"] == 1 and db.query(BrowserTask).one().status == "needs_human"
        assert len([m for m in rt.notifier.sent if "CAPTCHA" in m]) == 1  # not spammed: the same task alerts once per 2 hours


def test_unanswered_captcha_expires_after_a_day(client):
    login(client)
    from datetime import timedelta
    from app.db import utcnow
    page = FakePage({"https://s.example.com/a": RECAPTCHA})
    rt = _browser_on(client, page)
    with _db(client) as db:
        BA.add_urls(db, "https://s.example.com/a")
        db.commit()
        run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        t = db.query(BrowserTask).one()
        t.updated_at = utcnow() - timedelta(hours=BA.HUMAN_WAIT_HOURS + 1)
        db.commit()
        BA.run(db, rt, rt.cfg)
        db.commit()
        t = db.query(BrowserTask).one()
        assert t.status == "error" and "solve nahi kiya" in t.note and BA.SESSION["cdp"] is None


def test_watch_updates_price_and_stock_of_browser_products(client):
    login(client)
    url = "https://shop.example.com/lamp"
    page = FakePage({url: PRODUCT.replace("1,299.50", "999.00").replace("InStock", "OutOfStock")})
    rt = _browser_on(client, page)
    from datetime import timedelta
    from app.db import utcnow
    with _db(client) as db:
        p = Product(store_product_id="web-b1", sku="BR1", title="Desk Lamp", supplier_vid="br-x", supplier_price=Decimal("1299.50"), selling_price=Decimal("2599.00"), stock=5,
                    supplier_product_id=url, source="browser", listing_status="listed", last_synced_at=utcnow() - timedelta(hours=48))
        db.add(p)
        db.commit()
        res = run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        assert res["done"] == 1, res
        p = db.query(Product).one()
        assert p.supplier_price == Decimal("999.00") and p.selling_price == Decimal("1998.00") and p.stock == 0
        assert db.query(BrowserTask).one().kind == "watch" and "1299.50 -> 999.00" in db.query(BrowserTask).one().note
        run_job(db, rt, "browser_run", trigger="manual")
        assert db.query(BrowserTask).count() == 1  # freshly synced: no new watch task


def test_recipe_extracts_clicks_and_refuses_unknown_steps(client):
    tok = login(client)
    page = FakePage({"https://shop.example.com/": "<html><body>" + "<p>x</p>" * 50 + "</body></html>"})
    page.values = {"h1": "Welcome", "button.more": "More"}
    rt = _browser_on(client, page)
    steps = json.dumps([{"do": "goto", "url": "https://shop.example.com/"}, {"do": "wait", "sec": 0}, {"do": "click", "selector": "button.more"}, {"do": "scroll", "px": 300},
                        {"do": "extract", "selector": "h1", "as": "heading"}])
    assert post(client, "/browser/recipe", tok, steps=steps).status_code == 303
    post(client, "/browser/recipe", tok, steps=json.dumps([{"do": "type", "selector": "#password", "text": "x"}]))
    post(client, "/browser/recipe", tok, steps="not json")
    with _db(client) as db:
        assert db.query(BrowserTask).count() == 2
        res = run_job(db, rt, "browser_run", trigger="manual")
        db.commit()
        done = [t for t in db.query(BrowserTask).all() if t.status == "done"]
        bad = [t for t in db.query(BrowserTask).all() if t.status == "error"]
        assert len(done) == 1 and json.loads(done[0].result_json) == {"heading": "Welcome"} and page.clicks == ["button.more"]
        assert len(bad) == 1 and "Anjaan step" in bad[0].note  # typing / logins are not available in recipes


def test_browser_start_failure_is_reported_not_raised(client):
    login(client)
    rt = client.app.state.rt
    rt.notifier = MemoryNotifier()

    def boom(db):
        raise obscura.BrowserError("Obscura mila nahi.")
    BA.FACTORY = boom
    with _db(client) as db:
        MODE.set_on(db, "dropship", True)
        S.set_value(db, "browser_on", "true")
        BA.add_urls(db, "https://s.example.com/a")
        db.commit()
        res = run_job(db, rt, "browser_run", trigger="manual")
        assert res["errors"] == 1 and "Obscura" in res["note"] and db.query(BrowserTask).one().status == "queued"


def test_browser_page_and_settings(client):
    tok = login(client)
    with _db(client) as db:
        MODE.set_on(db, "dropship", True)
        db.commit()
    assert "Browser agent" in client.get("/browser").text
    assert client.get("/browser/live.png").status_code == 404  # no browser open yet
    post(client, "/browser/settings", tok, on="1", binary="", cdp_url="http://127.0.0.1:9333", args="", browser_port="9333", browser_batch="4", browser_watch_hours="12", markup="80")
    post(client, "/browser/add", tok, urls="https://shop.example.com/a\nbad")
    with _db(client) as db:
        c = BA.config(db)
        assert c["on"] and c["cdp_url"] == "http://127.0.0.1:9333" and c["batch"] == 4 and c["watch_hours"] == 12 and c["args"] == "serve --port {port}"
        assert db.query(BrowserTask).count() == 1
    assert "shop.example.com/a" in client.get("/browser").text


# ====================================== browser: the CDP client itself (against a tiny fake CDP server) ======================================
def test_cdp_client_speaks_flat_sessions_and_skips_events():
    from websockets.sync.server import serve
    seen = []

    def handler(ws):
        for raw in ws:
            m = json.loads(raw)
            seen.append(m)
            ws.send(json.dumps({"method": "Page.frameNavigated", "params": {}}))  # an event the client must skip
            meth, p = m["method"], m.get("params", {})
            res = {}
            if meth == "Target.createTarget":
                res = {"targetId": "T1"}
            elif meth == "Target.attachToTarget":
                res = {"sessionId": "S1"}
            elif meth == "Runtime.evaluate":
                e = p["expression"]
                val = {"document.readyState": "complete", "document.title": "Hi", "location.href": "https://x.example/", "document.documentElement.outerHTML": "<html>ok</html>"}.get(e, True)
                res = {"result": {"type": "string", "value": val}}
            elif meth == "Page.captureScreenshot":
                res = {"data": base64.b64encode(b"\x89PNGdata").decode()}
            out = {"id": m["id"], "result": res}
            if "sessionId" in m:
                out["sessionId"] = m["sessionId"]
            ws.send(json.dumps(out))

    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        c = obscura.Cdp(f"ws://127.0.0.1:{port}")
        assert c.session == "S1"
        c.goto("https://x.example/")
        assert c.html() == "<html>ok</html>" and c.title() == "Hi" and c.url() == "https://x.example/" and c.screenshot() == b"\x89PNGdata"
        c.click_at(10, 20)
        c.type_text("abc")
        c.press("Enter")
        methods = [m["method"] for m in seen]
        assert methods[:2] == ["Target.createTarget", "Target.attachToTarget"] and "Page.navigate" in methods
        assert all(m.get("sessionId") == "S1" for m in seen if m["method"].startswith(("Page.", "Runtime.", "Input.")))
        click = [m for m in seen if m["method"] == "Input.dispatchMouseEvent"]
        assert [m["params"]["type"] for m in click] == ["mousePressed", "mouseReleased"] and click[0]["params"]["x"] == 10
        assert [m for m in seen if m["method"] == "Input.insertText"][0]["params"]["text"] == "abc"
        c.close()
    finally:
        server.shutdown()


def test_cdp_client_reports_unreachable_browser():
    with pytest.raises(obscura.BrowserError, match="connect nahi hua"):
        obscura.Cdp("ws://127.0.0.1:1")


def test_obscura_binary_and_launch_settings(client, tmp_path):
    login(client)
    exe = tmp_path / "obscura.exe"
    exe.write_text("x")
    with _db(client) as db:
        assert obscura.settings(db)["args"] == "serve --port {port}"
        S.set_value(db, "obscura_path", str(exe))
        assert obscura.find_binary(db) == str(exe)
        S.set_value(db, "obscura_path", "")
        S.set_value(db, "obscura_path", str(tmp_path / "missing.exe"))
        assert obscura.find_binary(db) != str(tmp_path / "missing.exe")
        S.set_value(db, "browser_cdp_url", "ws://127.0.0.1:9222/devtools/browser/abc")
        assert obscura.ensure_server(db) == "ws://127.0.0.1:9222/devtools/browser/abc"


# ====================================== per-business websites ======================================
def test_dedicated_site_files_pin_the_business(client):
    plain = {f["file"]: f["data"] for f in hosting.site_files("https://api.example.com")}
    pod = {f["file"]: f["data"] for f in hosting.site_files("https://api.example.com", "pod")}
    ebook = {f["file"]: f["data"] for f in hosting.site_files("https://api.example.com", "ebook")}
    assert 'window.SHOP_BIZ = "";' in plain["config.js"] and 'window.SHOP_BIZ = "pod";' in pod["config.js"]
    assert plain["index.html"] == pod["index.html"] != ebook["index.html"]
    assert "/shop/ebooks" in ebook["index.html"] and "ebooks.html" in plain  # the main site also carries the ebook shop page
    assert all(r["destination"].startswith("https://api.example.com/") for r in json.loads(ebook["vercel.json"])["rewrites"])
    assert hosting.site_fingerprint("https://api.example.com") == hosting.site_fingerprint("https://api.example.com")


def test_business_deploy_uses_its_own_vercel_project(client, monkeypatch):
    tok = login(client)
    calls = []
    from app.services import hostcli

    def fake_deploy(db, project, backend, biz=""):
        calls.append((project, backend, biz))
        return {"site": f"https://{project}.vercel.app", "url": "u"}
    monkeypatch.setattr(hostcli, "vercel_deploy", fake_deploy)
    with _db(client) as db:
        r = BZ.deploy_site(db, "shop")
        assert r["ok"] is False or calls  # no backend yet: the fake is still called with an empty backend
    calls.clear()
    with _db(client) as db:
        S.set_value(db, "host_backend_url", "https://api.example.com")
        db.commit()
        r = BZ.deploy_site(db, "shop", "my-shop-site")
        assert r == {"ok": True, "site": "https://my-shop-site.vercel.app", "msg": "https://my-shop-site.vercel.app"}
        assert calls == [("my-shop-site", "https://api.example.com", "shop")]
        assert BZ.site_of(db, "shop") == "https://my-shop-site.vercel.app" and BZ.default_project(db, "shop") == "my-shop-site"
        assert BZ.deploy_due(db, ["pod", "ebook", "nope"]) == ["shop"]  # pod is a "shop" member; ebook's "content" site has no project saved yet
        S.set_value(db, "host_vercel_project", "main-shop")
        assert S.get(db, "host_vercel_project") == "main-shop"  # the main shop's settings are untouched
        db.commit()


def test_deploy_failure_is_recorded_not_raised(client, monkeypatch):
    login(client)
    from app.services import hostcli

    def boom(db, project, backend, biz=""):
        raise hostcli.CliError("Vercel login nahi hai")
    monkeypatch.setattr(hostcli, "vercel_deploy", boom)
    with _db(client) as db:
        r = BZ.deploy_site(db, "content")
        assert r["ok"] is False and "Vercel login" in r["msg"] and S.get(db, "biz_content_deploy").startswith("fail")


def test_business_deploy_route_validates(client, monkeypatch):
    tok = login(client)
    started = []
    monkeypatch.setattr(BZ, "deploy_async", lambda database, key, project="": started.append((key, project)))
    client.get("/business")
    post(client, "/business/deploy", tok, key="shop", project="Bad Name!")
    post(client, "/business/deploy", tok, key="shop", project="good-name")  # no backend yet
    assert started == []
    with _db(client) as db:
        S.set_value(db, "host_backend_url", "https://api.example.com")
        db.commit()
    post(client, "/business/deploy", tok, key="shop", project="good-name")
    post(client, "/business/deploy", tok, key="nope", project="good-name")
    assert started == [("shop", "good-name")]
    assert "Vercel project" in client.get("/business").text
