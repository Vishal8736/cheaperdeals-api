"""Ways a website customer can pay. Which ones are on is chosen on the Website page (shop_methods).

  manual    you receive money any way you like and press "Mark paid"
  upi       direct UPI (INR). QR + link carry the exact amount and order number. No fee. You confirm (Mark paid), customer may send the UTR
  razorpay  hosted gateway (it charges its own fee)

Honest note: card payments cannot be accepted without a card processor, and every processor charges. "No commission" is possible only with
UPI and bank transfer (manual).
"""
from __future__ import annotations

import hashlib
import hmac
from urllib.parse import quote as urlq

from . import shopcfg as C

ALL = ["manual", "upi", "razorpay", "stripe", "paypal"]
LABELS = {"manual": "Pay later (we send details)", "upi": "UPI (India)", "razorpay": "Card / UPI / NetBanking (Razorpay)",
          "stripe": "Card / Apple Pay / Google Pay (Stripe)", "paypal": "PayPal"}


def ready(db, method: str) -> bool:
    g = lambda k: C.get(db, k)  # noqa: E731
    return {"manual": True, "upi": bool(g("upi_vpa")), "razorpay": bool(g("razorpay_key_id") and C.read_secret(db, "razorpay_key_secret_enc")),
            "stripe": bool(C.read_secret(db, "stripe_secret_enc")), "paypal": bool(g("paypal_client_id") and C.read_secret(db, "paypal_secret_enc"))}.get(method, False)


def enabled(db) -> list[str]:
    want = [m.strip() for m in C.get(db, "shop_methods").split(",") if m.strip() in ALL]
    out = [m for m in want if ready(db, m)]
    return out or ["manual"]


def options(db) -> list[dict]:
    return [{"id": m, "label": LABELS[m]} for m in enabled(db)]


def prepare(db, so, method: str, *, redirect_url: str = "") -> dict:
    """Create what the customer needs to pay `so` with `method`. Raises ValueError (customer-safe) if the method does not fit the order."""
    if method not in enabled(db):
        raise ValueError("Ye payment tarika abhi available nahi hai.")
    so.pay_mode = method
    num = f"W{1000 + so.id}"
    if method == "manual":
        return {"note": C.get(db, "shop_pay_note")}
    if method == "upi":
        if so.currency != "INR":
            raise ValueError("UPI sirf INR (rupees) mein hota hai. Currency INR chuno.")
        vpa, name = C.get(db, "upi_vpa"), C.get(db, "upi_name") or C.get(db, "shop_name")
        link = f"upi://pay?pa={urlq(vpa)}&pn={urlq(name)}&am={so.total}&cu=INR&tn={urlq(num)}"
        return {"link": link, "vpa": vpa, "amount": str(so.total), "note": f"Order number {num} note mein likho. Payment ke baad UTR niche daalo."}
    if method == "razorpay":
        key, secret = C.get(db, "razorpay_key_id"), C.read_secret(db, "razorpay_key_secret_enc")
        r = C.client().post("https://api.razorpay.com/v1/orders", auth=(key, secret), json={"amount": int(so.total * 100), "currency": so.currency, "receipt": num})
        if r.status_code >= 300:
            raise RuntimeError(f"Razorpay ne order nahi banaya ({r.status_code}): {r.text[:160]}")
        so.pay_ref = str(r.json().get("id", ""))
        return {"order_id": so.pay_ref, "amount": int(so.total * 100), "currency": so.currency, "key": key}
    if method == "stripe":
        return _stripe_session(db, so, num, redirect_url)
    if method == "paypal":
        return _paypal_order(db, so, num, redirect_url)
    raise ValueError("Unknown payment method")


# ---- v24.73: Stripe + PayPal (cards / wallets for customers outside India) -----------------------------
ZERO_DECIMAL = {"BIF", "CLP", "DJF", "GNF", "JPY", "KMF", "KRW", "MGA", "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"}


def minor(total, currency: str) -> int:
    """Amount in the smallest unit Stripe wants (cents; whole units for zero-decimal currencies)."""
    return int(total) if (currency or "").upper() in ZERO_DECIMAL else int((total * 100).to_integral_value())


def _stripe_key(db) -> str:
    return C.read_secret(db, "stripe_secret_enc")


def _stripe_session(db, so, num: str, redirect_url: str) -> dict:
    if not redirect_url.startswith("http"):
        raise ValueError("Stripe ke liye website ka https address chahiye (order website se hi karo).")
    base = redirect_url.split("/#")[0]
    form = {"mode": "payment", "success_url": redirect_url, "cancel_url": base, "client_reference_id": num, "customer_email": so.email,
            "line_items[0][quantity]": "1", "line_items[0][price_data][currency]": so.currency.lower(),
            "line_items[0][price_data][unit_amount]": str(minor(so.total, so.currency)), "line_items[0][price_data][product_data][name]": f"Order {num}",
            "metadata[order_token]": so.token, "payment_intent_data[metadata][order_token]": so.token}
    r = C.client().post("https://api.stripe.com/v1/checkout/sessions", auth=(_stripe_key(db), ""), data=form)
    if r.status_code >= 300:
        raise RuntimeError(f"Stripe ne session nahi banaya ({r.status_code}): {r.text[:160]}")
    j = r.json()
    so.pay_ref = str(j.get("id", ""))
    return {"url": j.get("url", ""), "session": so.pay_ref}


def stripe_event_ok(secret: str, raw: bytes, header: str, now: float, tolerance: int = 300) -> bool:
    """Stripe-Signature: t=<unix>,v1=<hex>[,v1=...]; v1 = HMAC-SHA256(secret, "<t>.<raw body>"). Old timestamps are refused (replay)."""
    try:
        parts = [x.split("=", 1) for x in (header or "").split(",") if "=" in x]
        t = next(v for k, v in parts if k == "t")
        sigs = [v for k, v in parts if k == "v1"]
        if abs(now - int(t)) > tolerance:
            return False
    except (StopIteration, ValueError):
        return False
    good = hmac_hex(secret, t.encode() + b"." + raw) if secret else ""
    return bool(good) and any(hmac.compare_digest(good, x) for x in sigs)


def _pp_base(db) -> str:
    return "https://api-m.sandbox.paypal.com" if C.get(db, "paypal_sandbox") == "1" else "https://api-m.paypal.com"


def _pp_token(db) -> str:
    r = C.client().post(_pp_base(db) + "/v1/oauth2/token", auth=(C.get(db, "paypal_client_id"), C.read_secret(db, "paypal_secret_enc")), data={"grant_type": "client_credentials"})
    if r.status_code >= 300:
        raise RuntimeError(f"PayPal login fail ({r.status_code}): {r.text[:120]}")
    return r.json()["access_token"]


def _paypal_order(db, so, num: str, redirect_url: str) -> dict:
    if not redirect_url.startswith("http"):
        raise ValueError("PayPal ke liye website ka https address chahiye (order website se hi karo).")
    base = redirect_url.split("/#")[0]
    body = {"intent": "CAPTURE", "purchase_units": [{"reference_id": num, "custom_id": so.token, "amount": {"currency_code": so.currency.upper(), "value": str(so.total)}}],
            "payment_source": {"paypal": {"experience_context": {"return_url": f"{base}/?pp={so.token}", "cancel_url": base, "user_action": "PAY_NOW", "shipping_preference": "NO_SHIPPING"}}}}
    r = C.client().post(_pp_base(db) + "/v2/checkout/orders", headers={"Authorization": "Bearer " + _pp_token(db), "PayPal-Request-Id": so.token}, json=body)
    if r.status_code >= 300:
        raise RuntimeError(f"PayPal ne order nahi banaya ({r.status_code}): {r.text[:160]}")
    j = r.json()
    so.pay_ref = str(j.get("id", ""))
    url = next((x["href"] for x in j.get("links", []) if x.get("rel") in ("payer-action", "approve")), "")
    return {"url": url, "order": so.pay_ref}


def paypal_capture(db, so) -> tuple[bool, str]:
    """Called when the customer comes back from PayPal. We capture the order we created (the id comes from OUR database, never from the browser) and check amount + currency."""
    r = C.client().post(f"{_pp_base(db)}/v2/checkout/orders/{so.pay_ref}/capture", headers={"Authorization": "Bearer " + _pp_token(db), "PayPal-Request-Id": "cap-" + so.token, "Content-Type": "application/json"}, content=b"{}")
    j = r.json() if r.content else {}
    if r.status_code >= 300 and "ORDER_ALREADY_CAPTURED" not in r.text:
        return False, f"PayPal capture fail ({r.status_code}): {r.text[:140]}"
    try:
        cap = j["purchase_units"][0]["payments"]["captures"][0]
    except (KeyError, IndexError, TypeError):
        return False, "PayPal ne capture ki detail nahi di."
    if j.get("status") != "COMPLETED" or cap.get("status") != "COMPLETED":
        return False, "PayPal payment abhi poori nahi hui."
    if cap["amount"]["currency_code"] != so.currency.upper() or cap["amount"]["value"] != str(so.total):
        return False, "PayPal ki amount order se match nahi hui."
    return True, str(cap.get("id", ""))


# ---- signatures ------------------------------------------------------------------------------------
def hmac_hex(secret: str, data: bytes) -> str:
    return hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()


def razorpay_signature_ok(secret: str, order_id: str, payment_id: str, signature: str) -> bool:
    return bool(secret and order_id and payment_id and signature) and hmac.compare_digest(hmac_hex(secret, f"{order_id}|{payment_id}".encode()), signature)


def webhook_hex_ok(secret: str, raw: bytes, signature: str) -> bool:
    signature = (signature or "").removeprefix("sha256=")  # Razorpay sends plain hex
    return bool(secret and signature) and hmac.compare_digest(hmac_hex(secret, raw), signature)


# ---- refunds ---------------------------------------------------------------------------------------
def refund(db, so) -> tuple[bool, str]:
    """Razorpay: money goes back through its API. Everything else: you send it back yourself; we only record it."""
    if so.pay_mode == "razorpay" and so.payment_id and not so.payment_id.startswith(("manual", "payment")):
        r = C.client().post(f"https://api.razorpay.com/v1/payments/{so.payment_id}/refund",
                            auth=(C.get(db, "razorpay_key_id"), C.read_secret(db, "razorpay_key_secret_enc")), json={"amount": int(so.total * 100)})
        if r.status_code >= 300:
            return False, f"Razorpay refund fail ({r.status_code}): {r.text[:160]}"
        return True, "Razorpay se refund shuru ho gaya."
    if so.pay_mode == "stripe" and so.payment_id.startswith("pi_"):
        r = C.client().post("https://api.stripe.com/v1/refunds", auth=(_stripe_key(db), ""), data={"payment_intent": so.payment_id})
        if r.status_code >= 300:
            return False, f"Stripe refund fail ({r.status_code}): {r.text[:160]}"
        return True, "Stripe se refund shuru ho gaya."
    if so.pay_mode == "paypal" and so.payment_id and not so.payment_id.startswith(("manual", "payment")):
        r = C.client().post(f"{_pp_base(db)}/v2/payments/captures/{so.payment_id}/refund", headers={"Authorization": "Bearer " + _pp_token(db), "Content-Type": "application/json"}, content=b"{}")
        if r.status_code >= 300:
            return False, f"PayPal refund fail ({r.status_code}): {r.text[:160]}"
        return True, "PayPal se refund shuru ho gaya."
    return True, "Refund mark ho gaya. Paisa tumhe khud wapas bhejna hai (UPI/bank)."
