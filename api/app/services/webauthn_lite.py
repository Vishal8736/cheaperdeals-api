"""Minimal WebAuthn (passkey / Windows Hello face / Face ID / Android face unlock) verification, v24.47. Only what this app needs, built on `cryptography`
(already pinned) so no new dependency can break the install: attestation "none", user verification REQUIRED, ES256 (-7) and RS256 (-257) keys.
The face/fingerprint/PIN check itself happens inside the person's device; the server only sees a signature, never a face."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa


class WebAuthnError(Exception):
    pass


def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def b64d(s: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (ValueError, TypeError) as e:
        raise WebAuthnError("bad base64") from e


def new_challenge() -> str:
    return b64e(secrets.token_bytes(32))


# ---- tiny CBOR reader (ints, bytes, text, arrays, maps: all a COSE key / attestation object uses) --------------------------------------
def _cbor(data: bytes, i: int = 0, depth: int = 0):
    if depth > 8 or i >= len(data):
        raise WebAuthnError("bad cbor")
    b = data[i]
    major, info = b >> 5, b & 31
    i += 1
    if info < 24:
        n = info
    elif info in (24, 25, 26, 27):
        size = 1 << (info - 24)
        if i + size > len(data):
            raise WebAuthnError("bad cbor")
        n = int.from_bytes(data[i:i + size], "big")
        i += size
    else:
        raise WebAuthnError("unsupported cbor")
    if major == 0:
        return n, i
    if major == 1:
        return -1 - n, i
    if major in (2, 3):
        if i + n > len(data):
            raise WebAuthnError("bad cbor")
        raw = data[i:i + n]
        return (raw if major == 2 else raw.decode("utf-8", "replace")), i + n
    if major == 4:
        out = []
        for _ in range(n):
            v, i = _cbor(data, i, depth + 1)
            out.append(v)
        return out, i
    if major == 5:
        out = {}
        for _ in range(n):
            k, i = _cbor(data, i, depth + 1)
            v, i = _cbor(data, i, depth + 1)
            out[k] = v
        return out, i
    raise WebAuthnError("unsupported cbor")


def _client_data(raw_b64: str, kind: str, challenge: str, origin: str) -> bytes:
    raw = b64d(raw_b64)
    try:
        cd = json.loads(raw)
    except ValueError as e:
        raise WebAuthnError("bad clientDataJSON") from e
    if cd.get("type") != kind:
        raise WebAuthnError("wrong request type")
    if not hmac.compare_digest(str(cd.get("challenge", "")).encode(), challenge.encode()):
        raise WebAuthnError("challenge mismatch (old or replayed request)")
    if cd.get("origin") != origin:
        raise WebAuthnError(f"origin mismatch ({cd.get('origin')})")
    return raw


def _check_auth_data(ad: bytes, rp_id: str) -> int:
    if len(ad) < 37:
        raise WebAuthnError("short authenticator data")
    if not hmac.compare_digest(ad[:32], hashlib.sha256(rp_id.encode()).digest()):
        raise WebAuthnError("rpId mismatch")
    flags = ad[32]
    if not flags & 0x01:
        raise WebAuthnError("user presence missing")
    if not flags & 0x04:
        raise WebAuthnError("face/fingerprint/PIN check (user verification) was not done")
    return flags


def parse_registration(attestation_b64: str, client_b64: str, challenge: str, origin: str, rp_id: str) -> dict:
    """Validate a new credential and return {id, key, alg, count} to store. Attestation is not verified (format 'none' is what we ask for)."""
    _client_data(client_b64, "webauthn.create", challenge, origin)
    att, _ = _cbor(b64d(attestation_b64))
    if not isinstance(att, dict) or not isinstance(att.get("authData"), bytes):
        raise WebAuthnError("bad attestation object")
    ad = att["authData"]
    flags = _check_auth_data(ad, rp_id)
    if not flags & 0x40 or len(ad) < 55:
        raise WebAuthnError("no credential data")
    cid_len = int.from_bytes(ad[53:55], "big")
    if cid_len < 16 or cid_len > 1023 or len(ad) < 55 + cid_len:
        raise WebAuthnError("bad credential id")
    cid = ad[55:55 + cid_len]
    cose, _ = _cbor(ad, 55 + cid_len)
    if not isinstance(cose, dict):
        raise WebAuthnError("bad public key")
    alg, kty = cose.get(3), cose.get(1)
    if kty == 2 and alg == -7 and cose.get(-1) == 1 and isinstance(cose.get(-2), bytes) and isinstance(cose.get(-3), bytes):
        key = {"kty": "EC", "x": b64e(cose[-2]), "y": b64e(cose[-3])}
        ec.EllipticCurvePublicNumbers(int.from_bytes(cose[-2], "big"), int.from_bytes(cose[-3], "big"), ec.SECP256R1()).public_key()  # on the curve?
    elif kty == 3 and alg == -257 and isinstance(cose.get(-1), bytes) and isinstance(cose.get(-2), bytes):
        key = {"kty": "RSA", "n": b64e(cose[-1]), "e": b64e(cose[-2])}
        if int.from_bytes(cose[-1], "big").bit_length() < 2000:
            raise WebAuthnError("RSA key too small")
    else:
        raise WebAuthnError("unsupported key type (need ES256 or RS256)")
    return {"id": b64e(cid), "key": key, "count": int.from_bytes(ad[33:37], "big")}


def verify_assertion(cred: dict, auth_data_b64: str, client_b64: str, sig_b64: str, challenge: str, origin: str, rp_id: str) -> int:
    """Verify a login signature against the stored credential. Returns the new sign counter (store it); raises WebAuthnError otherwise."""
    raw_client = _client_data(client_b64, "webauthn.get", challenge, origin)
    ad = b64d(auth_data_b64)
    _check_auth_data(ad, rp_id)
    signed = ad + hashlib.sha256(raw_client).digest()
    sig = b64d(sig_b64)
    k = cred["key"]
    try:
        if k["kty"] == "EC":
            pub = ec.EllipticCurvePublicNumbers(int.from_bytes(b64d(k["x"]), "big"), int.from_bytes(b64d(k["y"]), "big"), ec.SECP256R1()).public_key()
            pub.verify(sig, signed, ec.ECDSA(hashes.SHA256()))
        elif k["kty"] == "RSA":
            pub = rsa.RSAPublicNumbers(int.from_bytes(b64d(k["e"]), "big"), int.from_bytes(b64d(k["n"]), "big")).public_key()
            pub.verify(sig, signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            raise WebAuthnError("unknown key")
    except (InvalidSignature, ValueError) as e:
        raise WebAuthnError("signature does not match") from e
    new = int.from_bytes(ad[33:37], "big")
    old = int(cred.get("count", 0))
    if (new or old) and new <= old:
        raise WebAuthnError("sign counter went backwards (cloned key?)")
    return new
