"""v24.73: Stripe Checkout + PayPal for customers outside India (create, verify, amount check, refund)."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from decimal import Decimal

import httpx

from app.models import Order, ShopOrder
from app.services import payments, shopcfg
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_shop import enable, order_body, seed
from tests.test_web import login


def _mock(handler):
    shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(handler))


def test_minor_units_and_stripe_signature():
    assert payments.minor(Decimal("12.34"), "USD") == 1234 and payments.minor(Decimal("500"), "JPY") == 500
    raw, now = b'{"a":1}', 1_700_000_000
    sig = hmac.new(b"whsec", f"{now}.".encode() + raw, hashlib.sha256).hexdigest()
    assert payments.stripe_event_ok("whsec", raw, f"t={now},v1={sig}", now)
    assert not payments.stripe_event_ok("whsec", raw, f"t={now},v1=bad", now)
    assert not payments.stripe_event_ok("whsec", raw, f"t={now},v1={sig}", now + 1000)  # replay
    assert not payments.stripe_event_ok("", raw, f"t={now},v1={sig}", now)


def test_stripe_checkout_webhook_and_refund(client):
    pid = seed(client)
    tok = login(client)
    enable(client, tok, "stripe", "manual", stripe_secret="sk_test_X", stripe_webhook_secret="whsec_T")
    calls = []

    def h(req: httpx.Request):
        calls.append((req.method, req.url.path, req.content.decode()))
        if req.url.path.endswith("/checkout/sessions"):
            return httpx.Response(200, json={"id": "cs_1", "url": "https://checkout.stripe.com/pay/cs_1"})
        return httpx.Response(200, json={"id": "re_1"})
    _mock(h)
    try:
        j = client.post("/shop/orders", json=order_body(pid, method="stripe"), headers={"origin": "https://shop.example"}).json()
        assert j["method"] == "stripe" and j["pay"]["url"].startswith("https://checkout.stripe.com/")
        body = calls[0][2]
        assert f"unit_amount%5D={int(Decimal(j['total']) * 100)}" in body.replace("[", "%5B").replace("]", "%5D") or f"unit_amount]={int(Decimal(j['total']) * 100)}" in body
        cents = int(Decimal(j["total"]) * 100)

        def send(amount, sig=None):
            raw = json.dumps({"type": "checkout.session.completed", "data": {"object": {"id": "cs_1", "payment_status": "paid", "amount_total": amount, "currency": j["currency"].lower(), "payment_intent": "pi_9"}}}).encode()
            t = int(time.time())
            s = sig or f"t={t},v1=" + hmac.new(b"whsec_T", f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
            return client.post("/shop/stripe/webhook", content=raw, headers={"stripe-signature": s})
        assert send(cents, "t=1,v1=bad").status_code == 401
        assert send(1).json()["ignored"] == "amount mismatch"
        with client.app.state.database.session() as db:
            assert db.query(Order).count() == 0
        assert send(cents).json()["ok"]
        send(cents)  # Stripe retries: still one order
        with client.app.state.database.session() as db:
            assert db.query(Order).count() == 1
            so = db.query(ShopOrder).first()
            assert so.payment_id == "pi_9"
            ok, msg = payments.refund(db, so)
        assert ok and "Stripe" in msg and calls[-1][1] == "/v1/refunds" and "payment_intent=pi_9" in calls[-1][2]
    finally:
        shopcfg.HTTP = None


def test_paypal_create_capture_checks_amount(client):
    pid = seed(client)
    tok = login(client)
    enable(client, tok, "paypal", "manual", paypal_client_id="CID", paypal_secret="SEC", paypal_sandbox="on")
    state = {"amount": None}

    def h(req: httpx.Request):
        p = req.url.path
        if p.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "AT"})
        if p.endswith("/v2/checkout/orders"):
            state["amount"] = json.loads(req.content)["purchase_units"][0]["amount"]
            assert "sandbox" in req.url.host
            return httpx.Response(200, json={"id": "PP1", "links": [{"rel": "payer-action", "href": "https://paypal.example/approve"}]})
        if p.endswith("/capture"):
            a = dict(state["amount"])
            a["value"] = state.get("paid", a["value"])
            return httpx.Response(201, json={"status": "COMPLETED", "purchase_units": [{"payments": {"captures": [{"id": "CAP1", "status": "COMPLETED", "amount": {"currency_code": a["currency_code"], "value": a["value"]}}]}}]})
        return httpx.Response(200, json={})
    _mock(h)
    try:
        j = client.post("/shop/orders", json=order_body(pid, method="paypal"), headers={"origin": "https://shop.example"}).json()
        assert j["pay"]["url"] == "https://paypal.example/approve"
        state["paid"] = "0.01"  # a cheaper capture must NOT pay the order
        assert client.post(f"/shop/orders/{j['token']}/paypal", json={}).status_code == 400
        with client.app.state.database.session() as db:
            assert db.query(Order).count() == 0
        state.pop("paid")
        assert client.post(f"/shop/orders/{j['token']}/paypal", json={}).json()["ok"]
        client.post(f"/shop/orders/{j['token']}/paypal", json={})  # reload of the return page: still one order
        with client.app.state.database.session() as db:
            assert db.query(Order).count() == 1 and db.query(ShopOrder).first().payment_id == "CAP1"
    finally:
        shopcfg.HTTP = None
