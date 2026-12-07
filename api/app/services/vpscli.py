"""v24.21: "kisi bhi VPS par host kar paye" - Vishal's ask. This is an ADDITIONAL way to run the backend, next to
the existing Render+Vercel+Neon flow (hostcli.py) - it does not touch or replace that flow at all.

Vishal gives this project his VPS's own SSH credentials (host, port, username, a password OR a private key, and
which OS it runs). This module then does, over that one SSH connection, exactly what `scripts/local_run.py`
already does on his own Windows PC - installs Python if it's missing, creates a venv, installs this project's
requirements, and starts the backend as a service that survives a reboot - except remotely, and it mirrors what
Render already runs in production (`cd api && uvicorn app.main:app --host 0.0.0.0 --port $PORT ...`), not some
new, unverified setup.

Security model, read this before changing anything here: this grants NO new capability beyond what Vishal's own
SSH client already gives him on a VPS that is his - it is the exact same "one trusted owner, full access" model the
v24.19 in-app Terminal already documented, just reaching a remote machine he owns instead of this one. The
password/private key is sealed at rest (`shopcfg.save_secret`, the same encrypted-settings helper every other
secret in this project already uses) and is only ever decrypted in memory for the one SSH connection being made -
it is never logged, never shown back in the UI, and this module has no "run an arbitrary remote command" entry
point of its own (unlike the local Terminal, which is deliberately that open-ended) - every remote step here is one
of the two fixed, reviewable scripts in `deploy/`.

A fresh VPS deployment is always a FRESH install: a brand-new SQLite database, a brand-new random SECRET_KEY and
INTERNAL_API_KEY, and DRY_RUN left ON by default (same default `hostcli.render_create()` already uses for a new
Render service) - it never copies this admin panel's current database, settings or secrets onto a machine Vishal
may not have finished securing yet. He sets his own admin username/password for the new VPS in the form below, and
reconfigures CJ/AI/etc. on the VPS's own admin panel afterwards, exactly like he would for any other fresh install.

NOT live-tested against a real VPS (there isn't one reachable from this sandbox) - only unit-tested against a
stand-in SSH server. Vishal should try this on a low-stakes VPS first."""
from __future__ import annotations

import io
import secrets as _secrets
import socket
import zipfile
from pathlib import Path
from typing import Callable

import paramiko

from . import codeaccess

DEPLOY_DIR = codeaccess.ROOT / "deploy"
LINUX_SCRIPT = DEPLOY_DIR / "vps_setup_linux.sh"
WINDOWS_SCRIPT = DEPLOY_DIR / "vps_setup_windows.ps1"

CONNECT_TIMEOUT = 20
RUN_TIMEOUT = 900  # a from-scratch Python/package install on a slow VPS can genuinely take a few minutes


class VpsError(Exception):
    pass


def _load_key(text: str, passphrase: str = ""):
    """A private key can be RSA/Ed25519/ECDSA - try each parser rather than guessing the type. (DSA/DSS is not
    tried: it's an obsolete, insecure key type that paramiko 5.x itself dropped support for generating.)"""
    last_err: Exception | None = None
    for cls in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
        try:
            return cls.from_private_key(io.StringIO(text), password=(passphrase or None))
        except Exception as e:  # noqa: BLE001 - genuinely trying several parsers in turn
            last_err = e
    raise VpsError(f"Private key padhi nahi gayi (galat format ya galat passphrase): {last_err}")


def _connect(host: str, port: int, user: str, auth_method: str, secret: str, passphrase: str = "") -> paramiko.SSHClient:
    if not host.strip():
        raise VpsError("VPS ka host/IP address do.")
    if not user.strip():
        raise VpsError("SSH username do.")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())  # trust-on-first-use, same as any first-time SSH connect
    try:
        if auth_method == "key":
            pkey = _load_key(secret, passphrase)
            client.connect(host.strip(), port=port or 22, username=user.strip(), pkey=pkey, timeout=CONNECT_TIMEOUT, banner_timeout=CONNECT_TIMEOUT, auth_timeout=CONNECT_TIMEOUT)
        else:
            client.connect(host.strip(), port=port or 22, username=user.strip(), password=secret, timeout=CONNECT_TIMEOUT, banner_timeout=CONNECT_TIMEOUT, auth_timeout=CONNECT_TIMEOUT)
    except paramiko.AuthenticationException as e:
        raise VpsError("Login fail ho gaya - username/password ya key check karo.") from e
    except (socket.timeout, TimeoutError) as e:
        raise VpsError("VPS tak pahunch nahi paye (timeout) - host/IP aur port check karo, firewall/security-group mein SSH port khula hai ya nahi.") from e
    except OSError as e:
        raise VpsError(f"Connect nahi ho paya: {e}") from e
    return client


def _run(client: paramiko.SSHClient, cmd: str, timeout: int = RUN_TIMEOUT) -> tuple[int, str, str]:
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    return code, out, err


def detect_os(client: paramiko.SSHClient) -> str:
    code, out, _ = _run(client, "uname -s", timeout=20)
    if code == 0 and ("linux" in out.lower() or "darwin" in out.lower()):
        return "linux"
    code, out, _ = _run(client, "ver", timeout=20)
    if "windows" in out.lower():
        return "windows"
    return "unknown"


def test_connection(host: str, port: int, user: str, auth_method: str, secret: str, passphrase: str = "") -> dict:
    try:
        client = _connect(host, port, user, auth_method, secret, passphrase)
    except VpsError as e:
        return {"ok": False, "msg": str(e), "os": ""}
    try:
        osname = detect_os(client)
        return {"ok": True, "msg": "Connection ho gaya.", "os": osname}
    finally:
        client.close()


def _build_code_zip() -> bytes:
    """Zips only `api/` (exactly what Render already runs in production) - no docs/tests/data/logs, and the same
    secret/DB/.env exclusions `services/codeaccess.py` already uses for the read-only code viewer, reused here so
    there is exactly one list of "never ships this" patterns in the project, not two."""
    src = codeaccess.ROOT / "api"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src.rglob("*")):
            if p.is_dir():
                continue
            rel = p.relative_to(src)
            if any(part in codeaccess.SKIP_DIRS for part in rel.parts[:-1]):
                continue
            if p.name in codeaccess.SKIP_NAMES or codeaccess.SKIP_PATTERNS.search(p.name):
                continue
            if p.suffix == ".pyc":
                continue
            zf.write(p, arcname=str(Path("api") / rel))
    return buf.getvalue()


def _sftp_write_bytes(sftp: paramiko.SFTPClient, remote_path: str, data: bytes) -> None:
    with sftp.open(remote_path, "wb") as f:
        f.write(data)


def _sftp_write_text(sftp: paramiko.SFTPClient, remote_path: str, text: str) -> None:
    _sftp_write_bytes(sftp, remote_path, text.encode("utf-8"))


def _env_file(admin_username: str, admin_password: str, port: int) -> str:
    secret_key = _secrets.token_urlsafe(40)
    internal_key = _secrets.token_urlsafe(40)
    lines = [
        "APP_ENV=production",
        "ENABLE_DEV_TOOLS=false",
        "INTERNAL_SCHEDULER=true",
        "DRY_RUN=true",  # same safety-first default hostcli.render_create() uses for any brand-new deployment
        "APP_TIMEZONE=Asia/Kolkata",
        f"SECRET_KEY={secret_key}",
        f"INTERNAL_API_KEY={internal_key}",
        f"ADMIN_USERNAME={admin_username or 'admin'}",
        f"ADMIN_PASSWORD={admin_password}",
        f"PORT={port}",
        "DATABASE_URL=sqlite:///./data/aio.db",
    ]
    return "\n".join(lines) + "\n"


def deploy(host: str, port: int, user: str, auth_method: str, secret: str, passphrase: str,
           os_choice: str, admin_username: str, admin_password: str, app_port: int,
           say: Callable[[str], None]) -> tuple[bool, str]:
    """Runs the whole remote setup, calling `say(line)` for every progress line (the router persists each one to the
    DB log as it arrives, same as `launch.py` already does for the Render/Vercel launcher). Returns (ok, url)."""
    if not admin_password or len(admin_password) < 8:
        say("Is VPS ke naye admin account ke liye kam se kam 8 akshar ka password do.")
        return False, ""
    try:
        client = _connect(host, port, user, auth_method, secret, passphrase)
    except VpsError as e:
        say(str(e))
        return False, ""
    try:
        osname = os_choice if os_choice in ("linux", "windows") else detect_os(client)
        if osname == "unknown":
            say("OS pehchana nahi gaya - 'Linux' ya 'Windows' khud chunkar dubara try karo.")
            return False, ""
        say(f"Connect ho gaya. OS: {osname}.")

        sftp = client.open_sftp()
        try:
            if osname == "linux":
                remote_dir = "/opt/aio-autonomous-business-framework"
                zip_path, env_path, script_path = "/tmp/aio_code.zip", "/tmp/aio.env", "/tmp/vps_setup_linux.sh"
                _run(client, f"mkdir -p {remote_dir}")
                say("Code zip bana rahe hain...")
                _sftp_write_bytes(sftp, zip_path, _build_code_zip())
                _sftp_write_text(sftp, env_path, _env_file(admin_username, admin_password, app_port))
                _sftp_write_text(sftp, script_path, LINUX_SCRIPT.read_text(encoding="utf-8"))
                say("Files VPS par bhej diye. Ab setup script chala rahe hain (Python/dependencies install ho sakta hai, isme kuch minute lag sakte hain)...")
                cmd = (f"APP_DIR={remote_dir} ZIP_PATH={zip_path} ENV_PATH={env_path} PORT={app_port} "
                       f"bash {script_path}")
            else:
                remote_dir = "C:\\aio-autonomous-business-framework"
                zip_path, env_path, script_path = "C:\\Windows\\Temp\\aio_code.zip", "C:\\Windows\\Temp\\aio.env", "C:\\Windows\\Temp\\vps_setup_windows.ps1"
                say("Code zip bana rahe hain...")
                _sftp_write_bytes(sftp, zip_path, _build_code_zip())
                _sftp_write_text(sftp, env_path, _env_file(admin_username, admin_password, app_port))
                _sftp_write_text(sftp, script_path, WINDOWS_SCRIPT.read_text(encoding="utf-8"))
                say("Files VPS par bhej diye. Ab setup script chala rahe hain (Python install ho sakta hai, isme kuch minute lag sakte hain)...")
                cmd = (f'powershell -NoProfile -ExecutionPolicy Bypass -File "{script_path}" '
                       f'-AppDir "{remote_dir}" -ZipPath "{zip_path}" -EnvPath "{env_path}" -Port {app_port}')
        finally:
            sftp.close()

        code, out, err = _run(client, cmd, timeout=RUN_TIMEOUT)
        for line in (out + ("\n" + err if err.strip() else "")).splitlines():
            if line.strip():
                say(line.rstrip())
        if code != 0:
            say(f"Script exit code {code} ke saath ruk gaya - upar ka log padho ki kahan atka.")
            return False, ""

        ok = "AIO_SETUP_OK" in out
        if ok:
            url = f"http://{host.strip()}:{app_port}/"
            say(f"Ho gaya. {url} par apna naya admin panel khulna chahiye (username/password wahi jo abhi diya).")
            return True, url
        say("Script poora chala par 'safal hua' ka signal nahi mila - upar ka log dekho.")
        return False, ""
    finally:
        client.close()
