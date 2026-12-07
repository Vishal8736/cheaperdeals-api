"""v24.21: "ye pura automation ko ham kise bhe vps par host kar paye" - Vishal's ask. NO real VPS is reachable
from this sandbox, so every test here either exercises vpscli.py's pure logic (zip scope, .env defaults, key
parsing) directly, or drives the full deploy() orchestration against a FAKE paramiko.SSHClient/SFTPClient stand-in
(no network at all) - never a real SSH connection. See docs/ASSUMPTIONS.md v24.21 for the explicit, honest
disclosure that this feature itself has not been tried against a real VPS."""
from __future__ import annotations

import io
import zipfile

import paramiko
import pytest

from app.services import shopcfg as C
from app.services import settings_service as S
from app.services import vpscli
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_web import login, post


# ---- fakes: a stand-in SSH/SFTP server, never a real network connection --------------------------------------
class _Stream:
    def __init__(self, data: bytes, code: int):
        self._data = data
        self.channel = _Channel(code)

    def read(self) -> bytes:
        return self._data


class _Channel:
    def __init__(self, code: int):
        self._code = code

    def recv_exit_status(self) -> int:
        return self._code


class _SFTPFile:
    def __init__(self, store: dict, path: str):
        self._store, self._path, self._buf = store, path, bytearray()

    def write(self, data: bytes) -> None:
        self._buf += data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self._store[self._path] = bytes(self._buf)


class FakeSFTP:
    def __init__(self, store: dict):
        self.store = store

    def open(self, path, mode="rb"):
        return _SFTPFile(self.store, path)

    def close(self) -> None:
        pass


class FakeSSHClient:
    """Stands in for paramiko.SSHClient: connect()/exec_command()/open_sftp() never touch the network."""

    def __init__(self, os_name: str = "linux", main_exit: int = 0, main_out: str = "setup ok\nAIO_SETUP_OK\n", auth_ok: bool = True):
        self.os_name, self.main_exit, self.main_out, self.auth_ok = os_name, main_exit, main_out, auth_ok
        self.commands: list[str] = []
        self.sftp_store: dict[str, bytes] = {}
        self.closed = False

    def set_missing_host_key_policy(self, policy) -> None:
        self.policy = policy

    def connect(self, hostname, port=22, username=None, password=None, pkey=None, timeout=None, banner_timeout=None, auth_timeout=None):
        if not self.auth_ok:
            raise paramiko.AuthenticationException("bad credentials")

    def exec_command(self, cmd, timeout=None):
        self.commands.append(cmd)
        if cmd.strip() == "uname -s":
            ok = self.os_name == "linux"
            return None, _Stream(b"Linux\n" if ok else b"", 0 if ok else 127), _Stream(b"", 0 if ok else 127)
        if cmd.strip() == "ver":
            ok = self.os_name == "windows"
            return None, _Stream(b"Microsoft Windows [Version 10.0]\n" if ok else b"", 0 if ok else 1), _Stream(b"", 0 if ok else 1)
        if cmd.startswith("mkdir -p"):
            return None, _Stream(b"", 0), _Stream(b"", 0)
        return None, _Stream(self.main_out.encode(), self.main_exit), _Stream(b"", self.main_exit)

    def open_sftp(self):
        return FakeSFTP(self.sftp_store)

    def close(self) -> None:
        self.closed = True


# ---- pure logic: zip scope -----------------------------------------------------------------------------------
def test_zip_only_contains_api_subtree_and_skips_secrets_and_caches():
    data = vpscli._build_code_zip()
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert any(n == "api/app/main.py" for n in names), "api/app/main.py must be in the zip"
    assert all(n.startswith("api/") for n in names), "nothing outside api/ should ship to the VPS"
    assert not any(n.startswith("api/tests/") for n in names)
    for bad in ("__pycache__", ".pytest_cache", ".venv", "/data/", "/logs/"):
        assert not any(bad in n for n in names), f"{bad} leaked into the VPS zip"
    assert not any(n.endswith(".env") or n.endswith(".db") or n.endswith(".pyc") for n in names)


# ---- pure logic: .env defaults -------------------------------------------------------------------------------
def test_env_file_always_sets_dry_run_true_and_production_env():
    text = vpscli._env_file("vishal", "a-strong-password", 8000)
    kv = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    assert kv["DRY_RUN"] == "true"  # a fresh VPS install always starts in rehearsal, same default as Render
    assert kv["APP_ENV"] == "production"
    assert kv["ENABLE_DEV_TOOLS"] == "false"
    assert kv["ADMIN_USERNAME"] == "vishal"
    assert kv["ADMIN_PASSWORD"] == "a-strong-password"
    assert kv["PORT"] == "8000"
    assert len(kv["SECRET_KEY"]) >= 32 and len(kv["INTERNAL_API_KEY"]) >= 32
    # two calls must mint two different secrets - never a fixed/reused key across VPS deployments
    kv2 = dict(line.split("=", 1) for line in vpscli._env_file("vishal", "a-strong-password", 8000).splitlines() if "=" in line)
    assert kv["SECRET_KEY"] != kv2["SECRET_KEY"]


# ---- pure logic: private key parsing -------------------------------------------------------------------------
def test_garbage_private_key_raises_vps_error_not_a_crash():
    with pytest.raises(vpscli.VpsError):
        vpscli._load_key("not a real private key")


# ---- connection + OS detection, against the fake SSH server -------------------------------------------------
def test_connect_requires_host_and_user():
    r = vpscli.test_connection("", 22, "root", "password", "x")
    assert r["ok"] is False and "host" in r["msg"].lower()
    r2 = vpscli.test_connection("1.2.3.4", 22, "", "password", "x")
    assert r2["ok"] is False


def test_bad_credentials_reported_in_hinglish(monkeypatch):
    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: FakeSSHClient(auth_ok=False))
    r = vpscli.test_connection("1.2.3.4", 22, "root", "password", "wrong-password")
    assert r["ok"] is False
    assert "login" in r["msg"].lower() or "password" in r["msg"].lower()


def test_detects_linux_and_windows(monkeypatch):
    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: FakeSSHClient(os_name="linux"))
    r = vpscli.test_connection("1.2.3.4", 22, "root", "password", "x")
    assert r["ok"] is True and r["os"] == "linux"

    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: FakeSSHClient(os_name="windows"))
    r2 = vpscli.test_connection("1.2.3.4", 22, "Administrator", "password", "x")
    assert r2["ok"] is True and r2["os"] == "windows"


# ---- full deploy() orchestration against the fake SSH/SFTP server -------------------------------------------
def test_deploy_success_uploads_zip_env_and_script_then_reports_url(monkeypatch):
    fake = FakeSSHClient(os_name="linux", main_exit=0, main_out="installing...\nAIO_SETUP_OK\n")
    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: fake)
    lines: list[str] = []
    ok, url = vpscli.deploy("1.2.3.4", 22, "root", "password", "secret123", "", "linux", "admin", "a-strong-password", 8000, say=lines.append)
    assert ok is True
    assert url == "http://1.2.3.4:8000/"
    assert "/tmp/aio_code.zip" in fake.sftp_store and len(fake.sftp_store["/tmp/aio_code.zip"]) > 0
    assert "/tmp/aio.env" in fake.sftp_store and b"DRY_RUN=true" in fake.sftp_store["/tmp/aio.env"]
    assert "/tmp/vps_setup_linux.sh" in fake.sftp_store
    assert any("bash /tmp/vps_setup_linux.sh" in c for c in fake.commands)
    assert fake.closed is True  # the SSH connection must always be closed, success or failure
    assert any(line for line in lines)  # progress was reported back for the UI log


def test_deploy_windows_uses_powershell_and_windows_paths(monkeypatch):
    fake = FakeSSHClient(os_name="windows", main_exit=0, main_out="installing...\nAIO_SETUP_OK\n")
    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: fake)
    ok, url = vpscli.deploy("5.6.7.8", 22, "Administrator", "password", "secret123", "", "windows", "admin", "a-strong-password", 9000, say=lambda m: None)
    assert ok is True and url == "http://5.6.7.8:9000/"
    assert any("powershell" in c.lower() for c in fake.commands)
    assert "C:\\Windows\\Temp\\aio_code.zip" in fake.sftp_store


def test_deploy_fails_cleanly_when_script_exits_nonzero(monkeypatch):
    fake = FakeSSHClient(os_name="linux", main_exit=1, main_out="pip install fail ho gaya\n")
    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: fake)
    lines: list[str] = []
    ok, url = vpscli.deploy("1.2.3.4", 22, "root", "password", "secret123", "", "linux", "admin", "a-strong-password", 8000, say=lines.append)
    assert ok is False and url == ""
    assert fake.closed is True


def test_deploy_rejects_short_admin_password():
    ok, url = vpscli.deploy("1.2.3.4", 22, "root", "password", "secret123", "", "linux", "admin", "short", 8000, say=lambda m: None)
    assert ok is False and url == ""


# ---- router: login/CSRF enforcement, and encrypted-credential round trip ------------------------------------
def test_page_requires_login(client):
    assert client.get("/vpshost").status_code == 303


def test_post_without_csrf_is_rejected(client):
    login(client)
    r = client.post("/vpshost/test", data={"host": "1.2.3.4", "user": "root", "secret": "x"})
    assert r.status_code == 403


def test_vpshost_appears_in_nav(client):
    login(client)
    html = client.get("/").text
    assert 'href="/vpshost"' in html


def test_deploy_route_runs_synchronously_in_tests_and_saves_encrypted_secret(client, monkeypatch):
    tok = login(client)
    fake = FakeSSHClient(os_name="linux", main_exit=0, main_out="ok\nAIO_SETUP_OK\n")
    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: fake)
    r = post(client, "/vpshost/deploy", tok, host="9.9.9.9", port="22", user="root", auth_method="password",
             secret="super-secret-pw", passphrase="", os_choice="linux", app_port="8000",
             admin_username="vishal", admin_password="a-strong-password")
    assert r.status_code == 303
    html = client.get("/vpshost").text
    assert "9.9.9.9:8000" in html  # the success URL is shown back
    db = client.app.state.database.SessionLocal()
    assert S.get(db, "vps_state", "") == "ok"
    assert C.read_secret(db, "vps_secret_enc") == "super-secret-pw"  # encrypted-settings round trip, same helper every other secret uses
    db.close()


def test_deploy_route_blank_secret_reuses_previously_saved_one(client, monkeypatch):
    tok = login(client)
    db = client.app.state.database.SessionLocal()
    C.save_secret(db, "vps_secret_enc", "already-saved-pw")
    db.commit()
    db.close()
    fake = FakeSSHClient(os_name="linux", main_exit=0, main_out="ok\nAIO_SETUP_OK\n")
    monkeypatch.setattr(vpscli.paramiko, "SSHClient", lambda: fake)
    r = post(client, "/vpshost/deploy", tok, host="9.9.9.9", port="22", user="root", auth_method="password",
             secret="", passphrase="", os_choice="linux", app_port="8000",
             admin_username="vishal", admin_password="a-strong-password")
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    assert S.get(db, "vps_state", "") == "ok"
    db.close()
