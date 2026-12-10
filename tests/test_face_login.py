"""v24.47: face lock (WebAuthn) with a software authenticator, login override, reset paths. Test credentials are throwaway: real ones live only in local.env."""
import base64
import hashlib
import json
import re
import struct

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app
from app.services import webauthn_lite as W
from tests.conftest import db_url_for

KEY = "i" * 32
ORIGIN = "https://testserver"
RP = "testserver"
USER, PW = "owner$$x", "test-pass-$$&&-9"


def b64e(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def cbor_bytes(b): return (bytes([0x40 | len(b)]) if len(b) < 24 else bytes([0x58, len(b)])) + b


def cose_ec(pub):
    n = pub.public_numbers()
    return b"\xa5\x01\x02\x03\x26\x20\x01\x21" + cbor_bytes(n.x.to_bytes(32, "big")) + b"\x22" + cbor_bytes(n.y.to_bytes(32, "big"))


class Soft:
    """A software authenticator: what Windows Hello / Face ID does inside the device."""
    def __init__(self):
        self.priv = ec.generate_private_key(ec.SECP256R1())
        self.cid = b"c" * 32
        self.count = 0

    def create(self, challenge, origin=ORIGIN, rp=RP, uv=True):
        ad = (hashlib.sha256(rp.encode()).digest() + bytes([0x41 | (0x04 if uv else 0)]) + struct.pack(">I", 0) + b"\0" * 16
              + len(self.cid).to_bytes(2, "big") + self.cid + cose_ec(self.priv.public_key()))
        att = b"\xa3\x63fmt\x64none\x67attStmt\xa0\x68authData" + b"\x59" + len(ad).to_bytes(2, "big") + ad
        cd = json.dumps({"type": "webauthn.create", "challenge": challenge, "origin": origin}).encode()
        return {"attestationObject": b64e(att), "clientDataJSON": b64e(cd)}

    def get(self, challenge, origin=ORIGIN, rp=RP, uv=True, ctype="webauthn.get"):
        self.count += 1
        ad = hashlib.sha256(rp.encode()).digest() + bytes([0x01 | (0x04 if uv else 0)]) + struct.pack(">I", self.count)
        cd = json.dumps({"type": ctype, "challenge": challenge, "origin": origin}).encode()
        sig = self.priv.sign(ad + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64e(self.cid), "authenticatorData": b64e(ad), "clientDataJSON": b64e(cd), "signature": b64e(sig)}


@pytest.fixture
def c(tmp_path):
    cfg = Config(app_env="test", database_url=db_url_for(tmp_path, "f"), secret_key="s" * 32, internal_api_key=KEY, admin_username=USER,
                 admin_password=PW, timezone="UTC", private_gate=False)
    app = create_app(cfg)
    app.state.database.drop_all()
    with TestClient(app, follow_redirects=False, base_url=ORIGIN) as cl:
        yield cl
    app.state.database.drop_all()
    app.state.database.engine.dispose()


def _login(c, user=USER, pw=PW):
    return c.post("/login", data={"username": user, "password": pw})


def _register(c, dev):
    tok = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/face").text).group(1)
    h = {"X-CSRF-Token": tok}
    o = c.post("/face/register/options", headers=h).json()
    return c.post("/face/register/verify", headers=h, json={**dev.create(o["publicKey"]["challenge"]), "name": "PC"})


def test_username_and_password_with_special_characters_work(c):
    assert _login(c).status_code == 303 and c.get("/orders").status_code == 200
    c.cookies.clear()
    assert _login(c, pw=PW[:-1]).status_code == 401 and _login(c, user="admin").status_code == 401


def test_face_lock_full_cycle(c):
    dev = Soft()
    _login(c)
    assert _register(c, dev).json() == {"ok": True} and "PC" in c.get("/face").text
    c.cookies.clear()
    r = _login(c)
    assert r.status_code == 303 and r.headers["location"] == "/login/face"
    assert c.get("/orders").status_code != 200  # the password alone is not enough any more
    ch = c.post("/login/face/options").json()["publicKey"]["challenge"]
    assert c.post("/login/face/verify", json=dev.get(ch)).json()["ok"] is True
    assert c.get("/orders").status_code == 200


def test_face_check_rejects_forgeries(c):
    dev, evil = Soft(), Soft()
    _login(c)
    _register(c, dev)
    for bad in ("wrong-origin", "wrong-sig", "no-uv", "replay", "wrong-type"):
        c.cookies.clear()
        _login(c)
        ch = c.post("/login/face/options").json()["publicKey"]["challenge"]
        body = {"wrong-origin": lambda: dev.get(ch, origin="https://evil.example"), "wrong-sig": lambda: {**evil.get(ch), "id": b64e(dev.cid)},
                "no-uv": lambda: dev.get(ch, uv=False), "wrong-type": lambda: dev.get(ch, ctype="webauthn.create"),
                "replay": lambda: dev.get("old-challenge")}[bad]()
        assert c.post("/login/face/verify", json=body).status_code == 401 and c.get("/orders").status_code != 200, bad
    c.cookies.clear()
    assert c.post("/login/face/options").status_code == 401  # no challenge without the password step


def test_sign_counter_must_increase(c):
    dev = Soft()
    _login(c)
    _register(c, dev)
    c.cookies.clear()
    _login(c)
    ch = c.post("/login/face/options").json()["publicKey"]["challenge"]
    assert c.post("/login/face/verify", json=dev.get(ch)).json()["ok"]
    c.cookies.clear()
    _login(c)
    ch2 = c.post("/login/face/options").json()["publicKey"]["challenge"]
    dev.count = 0  # a cloned key would show an old counter
    assert c.post("/login/face/verify", json=dev.get(ch2)).status_code == 401


def test_internal_admin_login_override_and_face_reset(c):
    h = {"X-Internal-Key": KEY}
    assert c.post("/internal/admin-login", json={"username": "newowner", "password": "short"}, headers=h).json()["ok"] is False
    assert c.post("/internal/admin-login", json={"username": "newowner", "password": "a-long-new-pass"}, headers=h).json()["ok"] is True
    assert _login(c).status_code == 401  # the env login no longer works
    assert _login(c, "newowner", "a-long-new-pass").status_code == 303
    _register(c, Soft())
    c.cookies.clear()
    assert _login(c, "newowner", "a-long-new-pass").headers["location"] == "/login/face"
    assert c.post("/internal/face-reset", headers=h).json() == {"ok": True}
    c.cookies.clear()
    assert _login(c, "newowner", "a-long-new-pass").headers["location"] == "/"
    assert c.post("/internal/admin-login", json={"username": "xxxxx", "password": "y" * 12}).status_code == 401


def test_webauthn_parser_rejects_garbage():
    for bad in ("", "AAAA", b64e(b"\xa1\x01\x01")):
        with pytest.raises(W.WebAuthnError):
            W.parse_registration(bad, bad, "c", ORIGIN, RP)


def test_local_env_is_read_verbatim_and_never_uploaded(tmp_path):
    import importlib.util
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("lr", root / "scripts" / "local_run.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    f = tmp_path / "local.env"
    f.write_text(f"ADMIN_USERNAME={USER}\nADMIN_PASSWORD={PW}\n", encoding="utf-8")
    assert m.read_env(f) == {"ADMIN_USERNAME": USER, "ADMIN_PASSWORD": PW}
    sys.path.insert(0, str(root / "api"))
    from app.services import gitpush
    assert "local.env" in gitpush.SKIP_NAMES
    assert "local.env" not in {p.name for p in gitpush.project_files()}


def test_login_sync_to_render_runs_once_per_change(c, monkeypatch):
    from app.services import launch, shopcfg
    from app.services import settings_service as S
    monkeypatch.setenv("ADMIN_USERNAME", USER)
    monkeypatch.setenv("ADMIN_PASSWORD", PW)
    monkeypatch.delenv("RENDER", raising=False)
    sent = []

    class R:
        status_code = 200
        def json(self): return {"ok": True}

    class H:
        def post(self, url, **kw):
            if "json" in kw:
                sent.append((url, kw["json"]["username"], kw["headers"]["X-Internal-Key"]))
            return R()
    monkeypatch.setattr(shopcfg, "client", lambda: H())
    with c.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_render_url", "https://x.onrender.com")
        shopcfg.save_secret(db, "host_internal_key_enc", "k" * 40)
        db.commit()
        assert launch.sync_admin_login(db) == "set" and launch.sync_admin_login(db) == "same"
        assert sent == [("https://x.onrender.com/internal/admin-login", USER, "k" * 40)]
        S.set_value(db, "face_reset_pending", "true")
        db.commit()
        assert launch.sync_face_reset(db) == "done" and launch.sync_face_reset(db) == "skip"
