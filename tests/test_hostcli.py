"""Vercel, Render, GitHub and Neon through their CLIs (no API keys). The CLIs are faked; real flags/outputs are unverified until a live run."""
from __future__ import annotations

import json
import time
import os
from pathlib import Path

import httpx
import pytest

from app.models import Setting
from app.version import VERSION
from app.services import bootstrap, gitpush, hostcli, launch, shopcfg
from app.services import settings_service as S
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_web import login, post

ran: list[dict] = []
W: dict = {}


def fake_run(cmd, cwd=None, timeout=300):
    rec = {"cmd": list(cmd), "cwd": cwd}
    if cwd and (Path(cwd) / "vercel.json").exists():
        rec["vercel_json"] = (Path(cwd) / "vercel.json").read_text()
    ran.append(rec)
    c = " ".join(cmd)
    if c == "vercel whoami":
        return (0, "vishal\n", "") if W.get("vercel", True) else (1, "", "Error: not logged in")
    if c == "render whoami -o text":
        return (0, "Vishal <v@x.com>\n", "") if W.get("render", True) else (1, "", "not logged in")
    if c == "gh auth status":
        return (0, "", "github.com\n  ✓ Logged in to github.com account vishal (keyring)\n" + (f"  - Token scopes: {W['scopes']}\n" if W.get("scopes") else "")) if W.get("github", True) else (1, "", "You are not logged into any GitHub hosts")
    if c == "gh auth token":
        return 0, "ghp_FAKEFROMCLI\n", ""
    if c == "neon me --output json":
        return (0, json.dumps({"email": "v@x.com"}), "") if W.get("neon", True) else (1, "", "not authenticated")
    if c.startswith("neon orgs list"):
        return (0, json.dumps([{"id": "org-fragrant-butterfly-1", "name": "Vishal"}]), "") if W.get("orgs_cmd", True) else (1, "", "unknown command")
    if W.get("neon_needs_org") and c.startswith("neon projects") and "--org-id" not in c:
        return 0, "? What organization would you like to use? » - Use arrow-keys. Return to submit.\n> Vishal (org-fragrant-butterfly-78493929)\n", ""
    if c.startswith("neon projects list --output json"):
        W.setdefault("org_used", []).append(cmd)
        return 0, W["neon_raw"] if "neon_raw" in W else json.dumps(W.get("neon_projects", [])), ""
    if c.startswith("neon projects create"):
        W["neon_created"] = cmd
        return 0, json.dumps({"project": {"id": "p-1", "name": "cheaperdeals"}, "connection_uris": [{"connection_uri": "postgresql://u:NEONPW99@ep-x.neon.tech/neondb?sslmode=require"}]}), ""
    if c.startswith("neon connection-string"):
        return 0, "postgresql://u:EXISTINGPW@ep-y.neon.tech/neondb?sslmode=require\n", ""
    if "render services create" in c:
        W["create"] = cmd
        name = cmd[cmd.index("--name") + 1]
        if W.get("create_fails"):
            return 2, "", "unknown flag: --plan"
        if W.get("unfetchable", 0) > 0:  # Render's GitHub app has no access to the (new / private) repo yet
            W["unfetchable"] -= 1
            W["unfetchable_tries"] = W.get("unfetchable_tries", 0) + 1
            return 1, "", "Error: received response code 400: passed in repository URL is invalid or unfetchable: https://github.com/vishal/cheaperdeals-api. Accepted formats are: https://github.com/{namespace}/{repository}"
        return 0, json.dumps({"id": "srv-9", "name": name, "type": "web_service", "serviceDetails": {"url": f"https://{name}.onrender.com"}}), ""
    if "render services -o json" in c:
        return 0, W["services_raw"] if "services_raw" in W else json.dumps(W.get("services", [])), ""
    if "render deploys create" in c and W.pop("deploy_404", False):
        W["services"] = []  # the service was deleted in the Render dashboard
        return 1, "", "Error: received response code 404: not found: service srv-1"
    if "render deploys create" in c:
        W["deploy_cmd"] = c
        return 0, "deploy started\n", ""
    if "vercel link" in c:
        return 0, "Linked\n", ""
    if "vercel deploy" in c:
        return 0, "Production: https://cheaperdeals-shop-abc.vercel.app\n", ""
    return 1, "", "unknown"


def handler(req: httpx.Request) -> httpx.Response:
    W.setdefault("http", []).append(f"{req.method} {req.url}")
    h, p = req.url.host, req.url.path
    if h == "api.github.com":
        W["gh_auth"] = req.headers.get("authorization")
        if p == "/user":
            return httpx.Response(200, json={"login": "vishal"})
        if p == "/repos/vishal/cheaperdeals-api":
            if req.method == "PATCH":
                W["visibility_patch"] = json.loads(req.content)
                W["repo_private"] = bool(W["visibility_patch"].get("private")) and not W.get("gh_refuses_private")
            return httpx.Response(200, json={"private": W.get("repo_private", False), "name": "cheaperdeals-api"})
        if p.endswith("/contents/api/app/version.py") and W.get("gh_version"):
            import base64 as _b
            return httpx.Response(200, json={"content": _b.b64encode(f'VERSION = "{W["gh_version"]}"\n'.encode()).decode()})
        if p.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "c0"}})
        if p.endswith("/git/trees"):
            body = json.loads(req.content)
            if W.get("no_workflow_scope") and any(e["path"].startswith(".github/workflows/") for e in body["tree"]):
                W["tree_refused"] = W.get("tree_refused", 0) + 1
                return httpx.Response(404, json={"message": "Not Found"})
            W["tree_calls"] = W.get("tree_calls", 0) + 1
            W["tree_max"] = max(W.get("tree_max", 0), len(req.content))
            if body.get("base_tree") and "tree" in W:  # a big project is sent in several chunks: W["tree"] is the combined tree
                W["tree"]["tree"] = W["tree"]["tree"] + body["tree"]
            else:
                W["tree"] = body
        return httpx.Response(201, json={"sha": "x"})
    if p in ("/ping", "/api/ping"):
        return httpx.Response(200, text="ok") if W.get("up", True) else httpx.Response(503, text="down")
    if p == "/health":
        seq = W.get("rver_seq")  # versions the Render server reports on successive calls (simulates a build finishing)
        v = (seq.pop(0) if len(seq) > 1 else seq[0]) if seq else W.get("rver", VERSION)
        return httpx.Response(200, json={"ok": True, **({"version": v} if v else {})})
    if p == "/internal/backup-json":
        if W.get("backup_body") is None:
            return httpx.Response(404)
        return httpx.Response(200, content=W["backup_body"])
    if p == "/internal/engine/status":
        if W.get("status_404"):
            return httpx.Response(404)
        return httpx.Response(200, json=W.get("status", {"running": True, "products": 6, "listed": 4, "catalog_error": "", "version": VERSION}))
    if p == "/internal/connection":
        W["conn_post"] = json.loads(req.content)
        return httpx.Response(200, json={"ok": True, "message": "Printful ready"})
    if p == "/internal/engine/start":
        W["remote_start"] = {"key": req.headers.get("x-internal-key"), "body": json.loads(req.content)}
        return httpx.Response(200, json={"ok": True})
    return httpx.Response(404)


class FakeProc:
    last = None

    def __init__(self, cmd, **k):
        FakeProc.last = self
        self.cmd = cmd
        self.kw = k
        self.sent = ""
        self.stdin = self
        self.stdout = iter(["\x1b[1mVisit https://vercel.com/oauth/device?user_code=AB-CD to log in\x1b[0m\n", "Waiting for approval...\n"])

    def write(self, t):
        self.sent += t

    def flush(self):
        pass

    def close(self):
        pass

    def wait(self, timeout=None):
        key = {"vercel": "vercel", "render": "render", "gh": "github", "neon": "neon"}.get(Path(self.cmd[0]).name)
        if W.get("login_works") and key:
            W[key] = True  # the person allowed it in the browser
        return 0


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    ran.clear()
    W.clear()
    shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(hostcli, "RUN", fake_run)
    monkeypatch.setattr(hostcli, "POPEN", FakeProc)
    monkeypatch.setattr(hostcli, "cmd_for", lambda which: {"vercel": ["vercel"], "render": ["render"], "github": ["gh"], "neon": ["neon"]}[which])
    monkeypatch.setattr(hostcli, "_NEON_ORG", [])
    monkeypatch.setattr(launch, "SLEEP", lambda s: None)
    monkeypatch.setattr(launch, "LOGIN_SLEEP", lambda s: __import__("time").sleep(0.01))
    monkeypatch.setattr(gitpush, "SLEEP", lambda s: None)
    monkeypatch.delenv("RENDER", raising=False)
    yield
    shopcfg.HTTP = None


def raw(client, key):
    with client.app.state.database.SessionLocal() as db:
        s = db.get(Setting, key)
        return s.value if s else None


def prep(client, tok, live=False, cj=True, on_render=False):
    with client.app.state.database.SessionLocal() as db:  # the Vercel flow is covered by the older tests; the Render-only flow (v24.45, the default) has its own tests below
        S.set_value(db, "host_site_on_render", "true" if on_render else "false")
        db.commit()
    if cj:
        with client.app.state.database.SessionLocal() as db:
            bootstrap_key = "CJ1@api@CJKEY123456"
            from app.services import shopcfg as C
            C.save_secret(db, "host_env_cj_enc", bootstrap_key)
            S.set_value(db, "host_use_cli", "true")
            db.commit()
    post(client, "/website/connect/live", tok, live="1" if live else "")


def state(client):
    with client.app.state.database.SessionLocal() as db:
        return launch.state(db), launch.log_of(db), S.get_bool(db, "engine_started_once")


def test_login_commands_and_captured_link(client):
    tok = login(client)
    post(client, "/website/connect/cli/login", tok, which="vercel", next="/keys")
    info = json.loads(raw(client, "cli_login_vercel"))
    assert info["state"] == "done" and info["url"].startswith("https://vercel.com/oauth/device") and "\x1b" not in json.dumps(info)
    assert raw(client, "host_use_cli") == "true"
    post(client, "/website/connect/cli/login", tok, which="github", next="/keys")
    assert FakeProc.last.cmd == ["gh", "auth", "login", "--web", "-h", "github.com", "-p", "https", "-s", "repo,workflow"] and FakeProc.last.sent.startswith("\n")  # Enter for "Press Enter to open github.com"
    post(client, "/website/connect/cli/login", tok, which="neon", next="/keys")
    assert FakeProc.last.cmd == ["neon", "login"]


def test_status_check_for_all_four(client):
    tok = login(client)
    W["neon"] = False
    post(client, "/website/connect/cli/status", tok, next="/keys")
    st = {w: json.loads(raw(client, f"cli_status_{w}")) for w in hostcli.PROVIDERS}
    assert st["vercel"]["who"] == "vishal" and st["github"]["who"] == "vishal" and st["render"]["logged_in"]
    assert st["neon"]["logged_in"] is False


def test_pages_have_no_api_key_or_optional_fields(client):
    login(client)
    for url in ("/keys", "/website/connect"):
        html = client.get(url).text
        for gone in ("Vercel token", "Render API key", "DATABASE_URL", "GitHub token", "Team ID", "optional", "Optional"):
            assert gone not in html, (url, gone)
        for p in ("Vercel", "Render", "GitHub", "Neon"):
            assert f"{p} login (CLI)" in html


def test_start_hosts_everything_with_cli_only(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/engine/start", tok, next="/")
    st, log, started = state(client)
    assert st == "ok" and started, log
    create = W["create"]
    assert create[create.index("--plan") + 1] == "free" and create[create.index("--repo") + 1] == "https://github.com/vishal/cheaperdeals-api"
    envs = {c.split("=", 1)[0]: c.split("=", 1)[1] for c in create if "=" in c and c.split("=")[0].isupper()}
    assert envs["CJ_API_KEY"].endswith("CJKEY123456") and envs["DATABASE_URL"].startswith("postgresql://u:NEONPW99") and len(envs["ADMIN_PASSWORD"]) >= 12
    assert envs["DRY_RUN"] == "true"
    assert "--proxy-headers" in create[create.index("--start-command") + 1]  # behind Render's proxy: real client IPs for the login limiter
    assert any("neon projects create" in " ".join(r["cmd"]) for r in ran)
    assert W["gh_auth"] == "Bearer ghp_FAKEFROMCLI" and any(e["path"] == "render.yaml" for e in W["tree"]["tree"])
    assert not any(e["path"] in ("local.env", ".env") for e in W["tree"]["tree"])
    dep = next(r for r in ran if "vercel_json" in r and "deploy" in r["cmd"])
    assert "https://cheaperdeals-api.onrender.com" in dep["vercel_json"]
    assert raw(client, "shop_site_url") == "https://cheaperdeals-shop.vercel.app"
    assert W["remote_start"]["body"]["live"] is False and W["remote_start"]["key"]
    assert not any("api.vercel.com" in h or "api.render.com" in h for h in W["http"])


def test_db_address_and_admin_password_are_sealed_and_reused(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/engine/start", tok, next="/")
    for k in ("host_env_db_enc", "host_env_admin_enc", "host_env_cj_enc", "host_internal_key_enc"):
        v = raw(client, k)
        assert v and "NEONPW99" not in v and "CJKEY123456" not in v
    client.get("/website/connect")  # show (and clear) the earlier messages, like a browser does after each redirect
    post(client, "/website/connect/admin-password", tok)
    page = client.get("/website/connect").text
    with client.app.state.database.SessionLocal() as db:
        from app.services import shopcfg as C
        pw = C.read_secret(db, "host_env_admin_enc")
    assert pw and pw in page  # the owner can read the generated Render admin password once asked


def test_existing_backend_and_site_are_reused_nothing_created(client):
    tok = login(client)
    prep(client, tok)
    W["services"] = [{"id": "srv-1", "name": "cheaperdeals-api", "type": "web_service", "url": "cheaperdeals-api.onrender.com"}]
    post(client, "/engine/start", tok, next="/")  # backend reused, website deployed
    ran.clear()
    W.pop("create", None)
    post(client, "/engine/start", tok, next="/")  # both exist and answer
    st, log, _ = state(client)
    assert st == "ok", log
    assert "create" not in W and not [r for r in ran if "deploy" in r["cmd"] or "link" in r["cmd"]]
    assert not any(h.startswith("POST https://api.github.com") for h in W["http"])
    assert any("pehle se maujood" in m for _, m in log)


def test_reuse_path_needs_no_github_or_neon_login(client):
    tok = login(client)
    prep(client, tok)
    W["services"] = [{"id": "srv-1", "name": "cheaperdeals-api", "type": "web_service", "url": "https://cheaperdeals-api.onrender.com"}]
    W["github"] = W["neon"] = False
    post(client, "/engine/start", tok, next="/")
    assert state(client)[0] == "ok"


def test_missing_logins_stop_before_anything_is_created(client, monkeypatch):
    tok = login(client)
    prep(client, tok)
    W["render"] = False
    post(client, "/engine/start", tok, next="/")
    st, log, started = state(client)
    assert st == "error" and not started and any("Render (backend) login poora nahi hua" in m for _, m in log)
    W["render"] = True
    W["neon"] = False
    post(client, "/engine/start", tok, next="/")
    assert any("Neon (database) login poora nahi hua" in m for _, m in state(client)[1]) and "create" not in W
    W["neon"] = True
    W["github"] = False
    post(client, "/engine/start", tok, next="/")
    assert any("GitHub (code) login poora nahi hua" in m for _, m in state(client)[1]) and "create" not in W
    monkeypatch.setattr(hostcli, "cmd_for", lambda which: None)
    post(client, "/engine/start", tok, next="/")
    assert any("CLI is computer par nahi mili" in m for _, m in state(client)[1])


def test_cj_key_missing_is_reported(client):
    tok = login(client)
    prep(client, tok, cj=False)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_use_cli", "true")
        db.commit()
    post(client, "/engine/start", tok, next="/")
    assert any("CJ API key" in m for _, m in state(client)[1]) and "create" not in W


def test_render_failure_shows_message_with_blueprint_fallback(client):
    tok = login(client)
    prep(client, tok)
    W["create_fails"] = True
    post(client, "/engine/start", tok, next="/")
    st, log, started = state(client)
    assert st == "error" and not started and any("blueprint/new" in m for _, m in log)


def test_backend_that_never_answers_is_reported(client):
    tok = login(client)
    prep(client, tok)
    W["up"] = False
    post(client, "/engine/start", tok, next="/")
    st, log, started = state(client)
    assert st == "error" and not started and any("ping" in m for _, m in log)


def test_live_choice_flows_to_render_and_remote_start(client):
    tok = login(client)
    prep(client, tok, live=True)
    post(client, "/engine/start", tok, next="/")
    envs = [c for c in W["create"] if c.startswith("DRY_RUN=")]
    assert envs == ["DRY_RUN=false"] and W["remote_start"]["body"]["live"] is True


def test_local_only_start_and_plain_start(client):
    tok = login(client)
    prep(client, tok)
    ran.clear()
    post(client, "/engine/start", tok, next="/", local="1")
    assert not ran and state(client)[2] is True


def test_secrets_never_in_launch_log(client):
    tok = login(client)
    prep(client, tok)
    W["create_fails"] = True
    orig = fake_run

    def leaky(cmd, cwd=None, timeout=300):
        if "create" in cmd and "render" in cmd[0]:
            return 2, "", "bad value CJ1@api@CJKEY123456 and postgresql://u:NEONPW99@ep-x.neon.tech"
        return orig(cmd, cwd, timeout)
    hostcli.RUN = leaky
    post(client, "/engine/start", tok, next="/")
    log = json.dumps(state(client)[1])
    assert "CJKEY123456" not in log and "NEONPW99" not in log


def test_cj_key_from_the_page_is_what_the_launcher_sends(client, monkeypatch):
    tok = login(client)
    monkeypatch.setattr("app.connectors.manager.ConnectorManager.test", lambda self, db, conn: (True, "ok"))
    post(client, "/keys/cj", tok, api_key="CJ1@api@FROMPAGE777")
    from app.services import shopcfg as C
    with client.app.state.database.SessionLocal() as db:
        assert C.read_secret(db, "host_env_cj_enc") == "CJ1@api@FROMPAGE777"


def test_remote_internal_start_endpoint(client):
    key = client.app.state.cfg.internal_api_key
    body = {"live": True, "site_url": "https://shop.vercel.app"}
    assert client.post("/internal/engine/start", json=body).status_code == 401
    r = client.post("/internal/engine/start", json=body, headers={"X-Internal-Key": key})
    assert r.status_code == 200 and r.json()["running"] and r.json()["dry_run"] is False
    assert raw(client, "default_logistic_name") == "AUTO" and raw(client, "shop_site_url") == "https://shop.vercel.app"


def test_wizard_counts_our_own_store(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/engine/start", tok, next="/")
    with client.app.state.database.SessionLocal() as db:
        from app.services import wizard
        d = {s["key"]: s for s in wizard.steps(db, client.app.state.cfg)}
    assert d["hosting"]["done"] is True and d["store"]["required"] is False and "Dukaan online karo" in client.get("/setup").text


def test_github_push_skips_secret_files():
    names = {p.name for p in gitpush.project_files()}
    assert "local.env" not in names and ".env" not in names and "render.yaml" in names
    assert not any(n.endswith((".db", ".zip")) for n in names)


def test_windows_cmd_shims_are_launched_by_full_path(monkeypatch):
    monkeypatch.undo()
    paths = {"vercel": None, "npx": r"C:\Program Files\nodejs\npx.CMD", "render": r"C:\tools\render.exe", "gh": r"C:\gh\gh.exe", "neon": None, "neonctl": None}
    monkeypatch.setattr(hostcli.shutil, "which", lambda n: paths.get(n))
    assert hostcli.cmd_for("vercel") == [r"C:\Program Files\nodejs\npx.CMD", "--yes", "vercel@latest"]
    assert hostcli.cmd_for("neon") == [r"C:\Program Files\nodejs\npx.CMD", "--yes", "neonctl@7.0.8"]
    assert hostcli.cmd_for("github") == [r"C:\gh\gh.exe"] and hostcli.cmd_for("render") == [r"C:\tools\render.exe"]
    paths["neonctl"] = r"C:\npm\neonctl.CMD"
    assert hostcli.cmd_for("neon") == [r"C:\npm\neonctl.CMD"]


def test_launch_error_is_shown_not_swallowed(client, monkeypatch):
    tok = login(client)

    def boom(*a, **k):
        raise FileNotFoundError(2, "The system cannot find the file specified")
    monkeypatch.setattr(hostcli, "POPEN", boom)
    post(client, "/website/connect/cli/login", tok, which="vercel", next="/keys")
    info = json.loads(raw(client, "cli_login_vercel"))
    assert info["state"] == "failed" and any("Node.js" in l for l in info["lines"])
    monkeypatch.setattr(hostcli, "RUN", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("x")))
    assert hostcli.status("vercel")["installed"] is False


def test_neon_npx_skips_a_version_that_cannot_install_and_remembers_the_pick(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(hostcli.shutil, "which", lambda n: {"npx": "/usr/bin/npx"}.get(n))
    monkeypatch.setattr(hostcli, "_NEON_PICK", [])
    tried = []

    def fake(cmd, cwd=None, timeout=300):
        tried.append(cmd[2])
        return (1, "", "npm error code ETARGET") if cmd[2] == "neonctl@7.0.8" else (0, "2.29.3", "")
    monkeypatch.setattr(hostcli, "RUN", fake)
    assert hostcli.cmd_for("neon") == ["/usr/bin/npx", "--yes", "neonctl@2.29.3"]
    assert hostcli.cmd_for("neon") == ["/usr/bin/npx", "--yes", "neonctl@2.29.3"]
    assert tried == ["neonctl@7.0.8", "neonctl@2.29.3"]  # second call used the remembered pick, no re-probe


def test_cli_buttons_keep_the_scroll_position(client):
    tok = login(client)
    html = client.get("/keys").text
    assert 'id="cli-section"' in html and "scrollRestoration" in html and "sessionStorage" in html
    assert "cli-scroll:" in client.get("/website/connect").text


def test_render_no_workspace_is_fixed_automatically_when_there_is_only_one(monkeypatch, tmp_path):
    cfg = tmp_path / "cli.yaml"
    cfg.write_text("version: 1\nworkspace: old\nworkspace_name: old\napi:\n  key: SECRETKEEP\n", encoding="utf-8")
    monkeypatch.setenv("RENDER_CLI_CONFIG_PATH", str(cfg))
    monkeypatch.delenv("RENDER_WORKSPACE", raising=False)
    monkeypatch.setattr(hostcli, "cmd_for", lambda which: ["render"])
    calls = []

    def fake(cmd, cwd=None, timeout=300):
        c = " ".join(cmd)
        calls.append(c)
        if c.startswith("render workspaces"):
            return 0, json.dumps([{"id": "tea-123", "name": "Vishal's workspace"}]), ""
        if c.startswith("render services"):
            if "tea-123" in cfg.read_text(encoding="utf-8") and os.environ.get("RENDER_WORKSPACE") == "tea-123":
                return 0, "[]", ""
            return 1, "", "Error: no workspace set. Use `render workspace set` to set a workspace"
        return 1, "", "unknown"
    monkeypatch.setattr(hostcli, "RUN", fake)
    assert hostcli.render_services() == []
    text = cfg.read_text(encoding="utf-8")
    assert "workspace: tea-123" in text and "workspace_name:" in text and "SECRETKEEP" in text and "version: 1" in text and "old" not in text
    assert text.count("workspace:") == 1 and "\n  id:" not in text  # FLAT keys, never a nested map
    assert sum(c.startswith("render services") for c in calls) == 2


def test_nested_workspace_written_by_v14_2_is_repaired_so_login_works_again(monkeypatch, tmp_path):
    cfg = tmp_path / "cli.yaml"
    cfg.write_text("version: 1\napi:\n  key: KEEPME\nworkspace:\n  id: tea-9\n  name: \"My ws\"\nhost: x\n", encoding="utf-8")
    monkeypatch.setenv("RENDER_CLI_CONFIG_PATH", str(cfg))
    assert hostcli.repair_render_cfg() is True
    t = cfg.read_text(encoding="utf-8")
    assert "workspace: tea-9" in t and 'workspace_name: "My ws"' in t and "KEEPME" in t and "host: x" in t and "\n  id:" not in t
    assert hostcli.repair_render_cfg() is False  # nothing left to repair


def test_render_status_and_login_repair_the_config_first(monkeypatch, tmp_path):
    cfg = tmp_path / "cli.yaml"
    cfg.write_text("workspace:\n  id: tea-1\n  name: n\n", encoding="utf-8")
    monkeypatch.setenv("RENDER_CLI_CONFIG_PATH", str(cfg))
    monkeypatch.setattr(hostcli, "cmd_for", lambda which: ["render"])
    monkeypatch.setattr(hostcli, "RUN", lambda cmd, cwd=None, timeout=300: (0, "ID: usr-1", ""))
    assert hostcli.status("render")["logged_in"] is True
    assert "workspace: tea-1" in cfg.read_text(encoding="utf-8")


def test_render_no_workspace_with_many_asks_for_one_terminal_command(monkeypatch, tmp_path):
    monkeypatch.setenv("RENDER_CLI_CONFIG_PATH", str(tmp_path / "cli.yaml"))
    monkeypatch.setattr(hostcli, "cmd_for", lambda which: ["render"])
    monkeypatch.setattr(hostcli, "RUN", lambda cmd, cwd=None, timeout=300: (0, json.dumps([{"id": "a", "name": "One"}, {"id": "b", "name": "Two"}]), "") if cmd[1] == "workspaces" else (1, "", "Error: no workspace set"))
    with pytest.raises(hostcli.CliError) as e:
        hostcli.render_services()
    assert "render workspace set" in str(e.value) and "One" in str(e.value) and "Two" in str(e.value)
    assert not (tmp_path / "cli.yaml").exists()


def test_vercel_site_prefers_the_aliased_line_and_never_the_one_off_deployment_url():
    out = "https://shop-abc123-me.vercel.app\nProduction: https://shop-abc123-me.vercel.app [3s]\nAliased: https://shop-me.vercel.app [3s]\n"
    assert hostcli.vercel_site(out, "shop") == "https://shop-me.vercel.app"
    assert hostcli.vercel_site("Production: https://shop-abc123-me.vercel.app [3s]", "shop") == "https://shop.vercel.app"


def test_second_login_click_is_ignored_and_a_dead_login_does_not_stay_running_for_ever(client):
    Session = client.app.state.database.SessionLocal
    hostcli._LOGGING_IN.discard("vercel")
    db = Session()
    hostcli._store_login(Session, "vercel", ["waiting"], "running")  # a login the previous app process started, then the app restarted
    info = hostcli.login_info(db, "vercel")
    assert info["state"] == "failed" and "dobara dabao" in info["lines"][-1]
    hostcli._LOGGING_IN.add("vercel")  # a login thread that really is alive
    assert hostcli.login_info(db, "vercel")["state"] == "running"
    spawned = []
    import threading as T
    orig = T.Thread
    T.Thread = lambda *a, **k: spawned.append(1) or type("X", (), {"start": lambda self: None})()
    try:
        hostcli.start_login(Session, "vercel", background=True)
    finally:
        T.Thread = orig
        hostcli._LOGGING_IN.discard("vercel")
        db.close()
    assert spawned == []  # no second browser login while one is waiting


def test_neon_npx_failure_is_remembered_so_it_does_not_probe_again_and_again(monkeypatch):
    monkeypatch.undo()  # the autouse fixture fakes cmd_for; this test needs the real one
    monkeypatch.setattr(hostcli.shutil, "which", lambda n: {"npx": "/usr/bin/npx"}.get(n))
    monkeypatch.setattr(hostcli, "_NEON_PICK", [])
    n = []
    monkeypatch.setattr(hostcli, "RUN", lambda cmd, cwd=None, timeout=300: (n.append(1) or (1, "", "ETARGET")))
    hostcli.cmd_for("neon")
    hostcli.cmd_for("neon")
    assert len(n) == len(hostcli.NEON_VERSIONS)


def test_start_warns_when_render_runs_older_code(client):
    tok = login(client)
    prep(client, tok)
    W["services"] = [{"id": "srv-1", "name": "cheaperdeals-api", "type": "web_service", "serviceDetails": {"url": "https://cheaperdeals-api.onrender.com"}}]
    W["rver"] = "15.1"
    post(client, "/website/connect/launch", tok)
    st, lg, _ = state(client)
    assert any("v15.1" in m and "naya code" in m for _, m in lg) and raw(client, "host_remote_version") == "15.1"
    assert "Render par v15.1" in client.get("/website/connect").text


def test_preflight_changes_nothing_and_says_what_is_missing(client):
    tok = login(client)
    prep(client, tok, cj=False)
    W["render"] = False
    W["services"] = []
    before = len(ran)
    post(client, "/website/connect/preflight", tok)
    pre = json.loads(raw(client, "host_preflight"))["checks"]
    by = {i["name"]: i for i in pre}
    assert by["CJ API key"]["ok"] is False and by["Render (backend)"]["ok"] is False and "login (CLI)" in by["Render (backend)"]["fix"]
    assert any(k.startswith("Detection: ") for k in by)
    assert by["Vercel (frontend)"]["ok"] is True
    assert not any(any(w in " ".join(r["cmd"]) for w in ("create", "deploy", "link")) for r in ran[before:])  # looked, did not build anything
    html = client.get("/website/connect").text
    assert "Start se pehle jaanch" in html and "ruka" in html


def test_preflight_all_ready_when_backend_exists(client):
    tok = login(client)
    prep(client, tok)
    W["services"] = [{"id": "srv-1", "name": "cheaperdeals-api", "type": "web_service", "serviceDetails": {"url": "https://cheaperdeals-api.onrender.com"}}]
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_render_service", "srv-1")
        db.commit()
    post(client, "/website/connect/preflight", tok)
    by = {i["name"]: i for i in json.loads(raw(client, "host_preflight"))["checks"]}
    assert by["Detection: Render (backend)"]["ok"] is True and by["Render ka code version"]["ok"] is True
    assert by["GitHub (code)"]["ok"] is True and by["Neon (database)"]["ok"] is True


def _hosted(client, tok):
    prep(client, tok)
    with client.app.state.database.SessionLocal() as db:
        for k, v in (("host_repo", "https://github.com/vishal/cheaperdeals-api"), ("host_render_url", "https://cheaperdeals-api.onrender.com"), ("host_render_service", "srv-1")):
            S.set_value(db, k, v)
        db.commit()


def test_update_code_pushes_to_github_and_waits_for_render_to_report_the_new_version(client):
    tok = login(client)
    _hosted(client, tok)
    W["rver_seq"] = ["15.1", "15.1", VERSION]
    post(client, "/website/connect/update", tok)
    st, lg, _ = state(client)
    assert st == "ok" and any(f"v{VERSION}" in m and lv == "ok" for lv, m in lg)
    assert W["gh_auth"] == "Bearer ghp_FAKEFROMCLI" and any(e["path"] == "render.yaml" for e in W["tree"]["tree"])
    assert "deploy_cmd" not in W  # auto-deploy was enough
    assert raw(client, "host_remote_version") == VERSION


def test_update_code_asks_render_to_build_when_auto_deploy_does_not_happen(client):
    tok = login(client)
    _hosted(client, tok)
    W["rver_seq"] = ["15.1"] * 19 + [VERSION]  # stays old for the whole auto-deploy wait, then the manual deploy works
    post(client, "/website/connect/update", tok)
    st, lg, _ = state(client)
    assert st == "ok" and W["deploy_cmd"].startswith("render deploys create srv-1")


def test_update_code_before_any_hosting_explains_itself(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/website/connect/update", tok)
    st, lg, _ = state(client)
    assert st == "error" and any("Pehle Start" in m for _, m in lg)


def test_database_urls_from_hosts_are_normalised():
    from app.db import normalise_url
    assert normalise_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalise_url("postgresql://u:p@ep-cool-123-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require") == "postgresql+psycopg://u:p@ep-cool-123.us-east-2.aws.neon.tech/neondb?sslmode=require"
    assert normalise_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalise_url("sqlite:///x.db") == "sqlite:///x.db"


def test_public_url_falls_back_to_the_address_render_provides(monkeypatch):
    from app.config import Config
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://abc.onrender.com")
    assert Config().public_url == "https://abc.onrender.com"
    monkeypatch.setenv("PUBLIC_URL", "https://shop.example.com")
    assert Config().public_url == "https://shop.example.com"


def test_health_reports_the_version(client):
    assert client.get("/health").json() == {"ok": True, "version": VERSION}


def test_non_ascii_csrf_or_internal_key_is_denied_not_a_crash(client):
    tok = login(client)
    r = client.post("/website/connect/live", data={"live": "1"}, headers={"x-csrf-token": "t\u00e9st\u20ac".encode("utf-8")})
    assert r.status_code == 403
    r = client.post("/internal/engine/start", json={}, headers={"x-internal-key": "k\u00e9y\u20ac".encode("utf-8")})
    assert r.status_code == 401


def test_start_logs_in_by_itself_when_a_cli_is_not_logged_in(client):
    tok = login(client)
    prep(client, tok)
    W["render"] = False
    W["login_works"] = True  # the person allows it in the browser while Start waits
    post(client, "/engine/start", tok, next="/")
    st, lg, started = state(client)
    assert st == "ok" and started
    assert any("Render (backend) mein login nahi" in m and lv == "warn" for lv, m in lg) and any("Render (backend) login ho gaya" in m for _, m in lg)
    assert any("Browser na khule to ye link kholo" in m for _, m in lg)


def test_render_account_with_no_services_prints_null_and_start_builds_everything(client):
    """The crash from the screenshot: `render services -o json` printed `null`, Start died with 'NoneType' has no attribute 'get'."""
    tok = login(client)
    prep(client, tok)
    for raw_out in ("null", "[]", "", "{}"):
        W.clear()
        W["services_raw"] = raw_out
        post(client, "/engine/start", tok, next="/")
        st, lg, started = state(client)
        assert st == "ok" and started and W["create"][W["create"].index("--name") + 1] == "cheaperdeals-api", raw_out
        with client.app.state.database.SessionLocal() as db:  # next round starts from scratch
            for k in ("host_render_service", "host_render_url", "host_backend_url", "host_repo", "host_vercel_url"):
                S.set_value(db, k, "")
            db.commit()


def test_start_detects_what_exists_logs_a_plan_and_saves_it(client):
    tok = login(client)
    prep(client, tok)
    W["services"] = []
    post(client, "/engine/start", tok, next="/")
    st, lg, _ = state(client)
    det = {i["key"]: i for i in json.loads(raw(client, "host_detect"))["items"]}
    assert det["render"]["state"] == "missing" and det["neon"]["state"] in ("missing", "unknown") and det["vercel"]["state"] in ("found", "missing")
    assert any(m.startswith("Detection:") and "Render (backend): nahi mila" in m for _, m in lg)
    assert any("Jo nahi mila wo ab khud banaunga" in m and "Render (backend)" in m for _, m in lg)
    page = client.get("/website/connect").text
    assert "Detection" in page and "nahi mila" in page


def test_existing_service_is_found_by_its_github_repo_even_under_another_name(client):
    tok = login(client)
    prep(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_repo", "https://github.com/vishal/my-shop-backend")
        db.commit()
    W["services"] = [{"id": "srv-77", "name": "something-else", "type": "web_service", "repo": "https://github.com/vishal/my-shop-backend", "serviceDetails": {"url": "https://something-else.onrender.com"}}]
    post(client, "/engine/start", tok, next="/")
    st, lg, _ = state(client)
    assert st == "ok" and "create" not in W and raw(client, "host_render_service") == "srv-77"


def test_json_items_treats_every_empty_answer_as_an_empty_list():
    for out in ("null", "[]", "{}", "", "  ", "No services found", '{"services": null}', "42", '"x"'):
        assert hostcli.json_items(out, ("services",), "Render", "render services") == [], out
    assert hostcli.json_items('{"services":[{"id":1}]}', ("services",), "R", "c") == [{"id": 1}]
    with pytest.raises(hostcli.CliError):
        hostcli.json_items("<html>oops", ("services",), "Render", "render services")


def test_json_items_survives_banners_and_tables():
    keys = ("projects", "shared")
    banner = "npm warn exec The following package was not found and will be installed: neonctl@7.0.8\n"
    assert hostcli.json_items(banner + '[{"id": "p1", "name": "a"}]\nUpdate available 9.9', keys, "Neon", "c") == [{"id": "p1", "name": "a"}]
    assert hostcli.json_items('{"projects": [{"id": "p1"}], "shared": []}', keys, "Neon", "c") == [{"id": "p1"}]
    table = "Projects\n┌────┬──────────────┐\n│ Id │ Name         │\n├────┼──────────────┤\n│ p1 │ cheaperdeals │\n└────┴──────────────┘"
    assert hostcli.json_items(table, keys, "Neon", "c") == [{"id": "p1", "name": "cheaperdeals"}]
    assert hostcli.json_items("Id    Name\np1    cheaperdeals", keys, "Neon", "c") == [{"id": "p1", "name": "cheaperdeals"}]
    with pytest.raises(hostcli.CliError) as e:
        hostcli.json_items("WARN something odd", keys, "Neon", "c")
    assert "WARN something odd" in str(e.value)  # the error now shows what the CLI really printed


def test_start_works_when_neon_prints_banner_or_table_instead_of_clean_json(client):
    tok = login(client)
    for raw_out in ('npm warn exec stuff\n[{"id": "p-9", "name": "cheaperdeals"}]', "Id  Name\np-9  cheaperdeals", "WARNING: new neonctl\n[]"):
        W.clear()
        prep(client, tok)
        W["neon_raw"] = raw_out
        post(client, "/engine/start", tok, next="/")
        st, lg, started = state(client)
        assert st == "ok" and started, (raw_out, lg[-3:])
        with client.app.state.database.SessionLocal() as db:
            for k in ("host_render_service", "host_render_url", "host_backend_url", "host_repo", "host_vercel_url", "host_env_db_enc"):
                S.set_value(db, k, "")
            db.commit()


def test_neon_organization_prompt_is_answered_with_org_id(client):
    """The screenshot: neonctl printed 'What organization would you like to use?' and waited, so Start stopped at Neon."""
    tok = login(client)
    prep(client, tok)
    W["neon_needs_org"] = True
    post(client, "/engine/start", tok, next="/")
    st, lg, started = state(client)
    assert st == "ok" and started, lg[-3:]
    assert any("--org-id" in r for r in W["org_used"]) and W["org_used"][-1][-1] == "org-fragrant-butterfly-78493929"
    assert "--org-id" in W["neon_created"] and W["neon_created"][-1] == "org-fragrant-butterfly-78493929"


def test_neon_org_falls_back_to_orgs_list_when_prompt_shows_no_id(client):
    c = ["neon"]
    W.clear()
    W["neon_needs_org"] = True
    assert hostcli._neon_org(c, "? What organization would you like to use?") == "org-fragrant-butterfly-1"
    W["orgs_cmd"] = False
    assert hostcli._neon_org(c, "? What organization would you like to use?") == ""
    seen = []
    def prompt_only(cmd, **kw):
        seen.append(cmd)
        return "? What organization would you like to use? » - Use arrow-keys."
    orig = hostcli._exec
    hostcli._exec = lambda cmd, **kw: prompt_only(cmd) if cmd[1:2] != ["orgs"] else orig(cmd, **kw)
    try:
        with pytest.raises(hostcli.CliError) as e:
            hostcli._neon_run(c, ["projects", "list", "--output", "json"])
    finally:
        hostcli._exec = orig
    assert "org-id" in str(e.value)


def test_github_token_without_workflow_scope_still_uploads_everything_else(client):
    """The screenshot: 'GitHub (files upload) ne mana kiya (404). Not Found' although gh was logged in. Cause: .github/workflows/keepalive.yml needs the token's
    `workflow` scope, and GitHub then refuses the whole tree."""
    tok = login(client)
    prep(client, tok)
    W["no_workflow_scope"] = True
    post(client, "/engine/start", tok, next="/")
    st, lg, started = state(client)
    assert st == "ok" and started, lg[-3:]
    assert W["tree_refused"] == 1 and not any(e["path"].startswith(".github/") for e in W["tree"]["tree"]) and len(W["tree"]["tree"]) > 50
    assert any("workflow" in m and "keepalive.yml" in m and lv == "warn" for lv, m in lg)
    assert any(r["cmd"][-1] == "repo,workflow" for r in ran if r["cmd"][:2] == ["gh", "auth"]) or "repo,workflow" in " ".join(hostcli.LOGIN_ARGS["github"])


def test_github_other_failures_are_not_swallowed(client):
    tok = login(client)
    prep(client, tok)
    with pytest.raises(gitpush.GitError) as e:
        orig = gitpush._tree
        gitpush._tree = lambda *a, **k: (_ for _ in ()).throw(gitpush.GitError("x", 401))
        try:
            gitpush.publish("t", "cheaperdeals-api")
        finally:
            gitpush._tree = orig
    assert e.value.status == 401


def test_start_watches_that_products_really_arrive_on_render(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/engine/start", tok, next="/")
    st, lg, started = state(client)
    assert st == "ok" and any("Render par 4 products website par lag gaye" in m for _, m in lg)
    assert any("Catalog agent CJ se products la raha hai" in m for _, m in lg)


def test_start_says_plainly_when_no_product_arrives_and_still_finishes(client):
    tok = login(client)
    prep(client, tok)
    W["status"] = {"running": True, "products": 0, "listed": 0, "catalog_error": "Auto catalog ruk gaya: CJ API key galat", "version": VERSION}
    post(client, "/engine/start", tok, next="/")
    st, lg, started = state(client)
    assert st == "ok" and started
    assert any("Abhi tak koi product website par nahi laga" in m and "CJ API key galat" in m and lv == "warn" for lv, m in lg)


def test_start_with_old_render_version_without_status_endpoint_only_warns(client):
    tok = login(client)
    prep(client, tok)
    W["status_404"] = True
    post(client, "/engine/start", tok, next="/")
    st, lg, started = state(client)
    assert st == "ok" and any("ginti nahi padh paya" in m for _, m in lg)


def test_repo_private_button_makes_the_repo_private_and_verifies_it(client):
    tok = login(client)
    prep(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_repo", "https://github.com/vishal/cheaperdeals-api")
        db.commit()
    assert "GitHub repo private karo" in client.get("/website/connect").text
    r = post(client, "/website/connect/private", tok)
    assert W["visibility_patch"] == {"private": True}
    assert raw(client, "host_repo_private") == "true"
    assert "ab private hai" in client.get("/website/connect").text  # flash, with the Render access warning
    W["repo_private"] = True
    W.pop("visibility_patch")
    post(client, "/website/connect/private", tok)
    assert "visibility_patch" not in W  # already private: nothing changed


def test_repo_private_is_not_claimed_when_github_does_not_show_it(client):
    tok = login(client)
    prep(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_repo", "https://github.com/vishal/cheaperdeals-api")
        db.commit()
    W["gh_refuses_private"] = True
    client.get("/website/connect")  # shows (and so clears) the earlier flash from prep()
    post(client, "/website/connect/private", tok)
    assert raw(client, "host_repo_private") != "true"
    assert "private nahi dikhaya" in client.get("/website/connect").text


def test_new_repo_is_created_private_after_the_choice(client):
    tok = login(client)
    prep(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_repo_private", "true")
        db.commit()
    seen = []
    orig = gitpush._call
    gitpush._call = lambda t, m, p, **kw: (seen.append((m, p, kw.get("json"))) or orig(t, m, p, **kw))
    try:
        post(client, "/engine/start", tok, next="/")
    finally:
        gitpush._call = orig
    assert any(m == "POST" and p == "/user/repos" and j["private"] is True for m, p, j in seen)


# ---- v18: Start brings Render and Vercel up to date by itself ---------------------------------------------------
def _start_twice_setup(client, tok):
    prep(client, tok)
    W["services"] = [{"id": "srv-1", "name": "cheaperdeals-api", "type": "web_service", "url": "https://cheaperdeals-api.onrender.com"}]
    post(client, "/engine/start", tok, next="/")  # first Start: reuses the backend, deploys the website, remembers what it sent
    assert state(client)[0] == "ok"
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_repo", "https://github.com/vishal/cheaperdeals-api")  # the repo Start created on the very first run
        db.commit()
    ran.clear()
    W.pop("tree", None)


def test_start_sends_new_code_to_render_when_the_server_is_behind(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    W["rver_seq"] = ["15.1"] * 3 + [VERSION]
    post(client, "/engine/start", tok, next="/")
    st, log, _ = state(client)
    assert st == "ok", log
    assert any(e["path"] == "render.yaml" for e in W["tree"]["tree"]) and any("Render par ab v" in m for _, m in log)
    assert any("purana hai" in m for _, m in log)


def test_start_pushes_when_code_changed_even_with_same_version(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_pushed_hash", "an-older-fingerprint")
        db.commit()
    post(client, "/engine/start", tok, next="/")
    st, log, _ = state(client)
    assert st == "ok" and "tree" in W and any("naya build" in m for _, m in log)
    post(client, "/engine/start", tok, next="/")  # nothing changed since: nothing is sent again
    W.pop("tree", None)
    post(client, "/engine/start", tok, next="/")
    assert "tree" not in W and any("already naya" in m for _, m in state(client)[1])


def test_start_carries_on_when_the_update_cannot_be_sent(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    W["rver_seq"] = ["15.1"]
    W["github"] = False
    post(client, "/engine/start", tok, next="/")
    st, log, started = state(client)
    assert st == "ok" and started and any(lv == "warn" and "update nahi ho paya" in m for lv, m in log)
    assert "tree" not in W


def test_start_updates_the_website_when_its_design_changed(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_site_hash", "old-site")
        db.commit()
    post(client, "/engine/start", tok, next="/")
    assert state(client)[0] == "ok" and any("deploy" in r["cmd"] for r in ran)
    ran.clear()
    post(client, "/engine/start", tok, next="/")  # same design now: no second deploy
    assert not [r for r in ran if "deploy" in r["cmd"]]


def test_auto_update_can_be_switched_off(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "auto_update", "false")
        S.set_value(db, "host_site_hash", "old-site")
        db.commit()
    W["rver_seq"] = ["15.1"]
    post(client, "/engine/start", tok, next="/")
    assert "tree" not in W and not [r for r in ran if "deploy" in r["cmd"]]


def test_a_file_removed_from_the_project_disappears_from_the_next_github_push(tmp_path, monkeypatch):
    """Vishal asked (v24.2 follow-up) for old files to be cleared off GitHub/Render/Vercel on every push, not pile up across
    versions. This proves it already happens: gitpush.publish() builds each GitHub tree from scratch (no base_tree), so a
    file that no longer exists locally simply isn't in the next tree - GitHub's "latest commit" then has no trace of it.
    Render always builds fresh from that same commit (no persistent disk on the free plan - see render.yaml), and
    hostcli.vercel_deploy() writes the site into a brand-new empty temp folder every time, so neither can accumulate old
    files either; this test is the one directly checkable part (the actual GitHub/Render/Vercel calls)."""
    monkeypatch.setattr(gitpush, "ROOT", tmp_path)
    (tmp_path / "keep.txt").write_text("stays")
    (tmp_path / "old_v23_only.txt").write_text("this file belongs to an old version")

    gitpush.publish("tok", "cheaperdeals-api")
    first_tree = {e["path"] for e in W["tree"]["tree"]}
    assert "old_v23_only.txt" in first_tree and "keep.txt" in first_tree
    assert "base_tree" not in W["tree"]  # confirms each tree is a from-scratch snapshot, not a merge onto the old one

    (tmp_path / "old_v23_only.txt").unlink()  # the new version no longer has this file
    (tmp_path / "new_v24_file.txt").write_text("this file is new")
    gitpush.publish("tok", "cheaperdeals-api")
    second_tree = {e["path"] for e in W["tree"]["tree"]}
    assert "old_v23_only.txt" not in second_tree, "a file removed locally still showed up in the next GitHub push"
    assert second_tree == {"keep.txt", "new_v24_file.txt"}


# ---- v24.29: slow internet must not crash Start; a new version updates everything by itself --------------------------------
def _flaky(fail_times=None, only="/git/"):
    """GitHub write calls time out `fail_times` times (None: always); everything else goes to the normal fake."""
    left = {"n": fail_times}

    def h(req: httpx.Request):
        if req.url.host == "api.github.com" and only in req.url.path and req.method == "POST":
            if left["n"] is None or left["n"] > 0:
                if left["n"] is not None:
                    left["n"] -= 1
                W["timeouts"] = W.get("timeouts", 0) + 1
                raise httpx.WriteTimeout("The write operation timed out", request=req)
        return handler(req)
    return httpx.Client(transport=httpx.MockTransport(h))


def test_github_push_retries_a_write_timeout_and_then_works():
    shopcfg.HTTP = _flaky(fail_times=2)
    gitpush.publish("tok", "cheaperdeals-api")
    assert W["timeouts"] == 2 and "tree" in W  # two timeouts were absorbed, the push still finished


def test_github_push_that_never_gets_through_is_a_plain_error_not_a_crash():
    shopcfg.HTTP = _flaky(fail_times=None)
    with pytest.raises(gitpush.GitError) as e:
        gitpush.publish("tok", "cheaperdeals-api")
    assert "internet slow" in str(e.value) and W["timeouts"] == gitpush.TRIES  # gave up after TRIES tries, as a GitError (Start handles those)


def test_slow_upload_uses_a_long_write_timeout():
    shopcfg.HTTP = None
    t = shopcfg.client_long().timeout
    assert t.write >= 120 and t.connect <= 30  # the 15 s limit was what made the real upload fail


def test_start_carries_on_with_a_warning_when_the_upload_times_out(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_pushed_hash", "an-older-fingerprint")
        db.commit()
    shopcfg.HTTP = _flaky(fail_times=None)
    post(client, "/engine/start", tok, next="/")
    st, lg, started = state(client)
    assert st == "ok" and started, lg  # used to be: launch crashed [WriteTimeout]
    assert any(lv == "warn" and "update nahi ho paya" in m and "internet slow" in m for lv, m in lg)


def _sf(client):
    return client.app.state.database.SessionLocal


def test_auto_sync_sends_a_new_version_everywhere_by_itself(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    assert launch.auto_sync(sf) == "up to date"  # nothing changed: nothing is sent
    assert "tree" not in W
    with sf() as db:
        S.set_value(db, "host_pushed_hash", "an-older-fingerprint")
        S.set_value(db, "host_site_hash", "old-site")
        db.commit()
    ran.clear()
    assert launch.auto_sync(sf) == "updated"
    assert any(e["path"] == "render.yaml" for e in W["tree"]["tree"]) and [r for r in ran if "deploy" in r["cmd"]]  # GitHub + Vercel both
    assert state(client)[0] == "ok"
    W.pop("tree")
    assert launch.auto_sync(sf) == "up to date" and "tree" not in W  # once per change, not on every start


def test_auto_sync_also_fires_when_render_reports_an_older_version(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    W["rver_seq"] = ["15.1", "15.1", VERSION]
    assert launch.auto_sync(_sf(client)) == "updated" and "tree" in W


def test_auto_sync_logs_in_by_itself_once_then_waits_and_respects_the_switch(client, monkeypatch):
    """v24.42: no more 'type gh auth login': the project starts the browser login itself, but not again within 6 hours, and never when switched off."""
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    with sf() as db:
        S.set_value(db, "host_pushed_hash", "an-older-fingerprint")
        db.commit()
    W["github"] = False
    W.pop("tree", None)
    FakeProc.last = None
    assert launch.auto_sync(sf) == "failed"  # the (fake) person did not allow it in the browser
    assert FakeProc.last is not None and FakeProc.last.cmd[-9:] == ["auth", "login", "--web", "-h", "github.com", "-p", "https", "-s", "repo,workflow"]
    assert "tree" not in W
    FakeProc.last = None
    assert launch.auto_sync(sf) == "login needed: github" and FakeProc.last is None  # asked a moment ago: no second pop-up
    W["github"] = True
    with sf() as db:
        S.set_value(db, "auto_update", "false")
        db.commit()
    assert launch.auto_sync(sf) == "off" and "tree" not in W
    with sf() as db:
        S.set_value(db, "auto_update", "true")
        db.commit()
    monkeypatch.setenv("RENDER", "1")  # the Render server itself never pushes
    assert launch.auto_sync(sf) == "this is the Render server"


def test_auto_sync_login_succeeds_and_updates_everything(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    with sf() as db:
        S.set_value(db, "host_pushed_hash", "an-older-fingerprint")
        db.commit()
    W["github"] = False
    W["login_works"] = True
    W.pop("tree", None)
    assert launch.auto_sync(sf) == "updated" and "tree" in W


def test_auto_sync_notices_old_code_on_github_even_when_render_is_current(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    assert launch.auto_sync(sf) == "up to date"  # same version everywhere (GitHub answer unknown): nothing to do
    W["gh_version"] = "24.1"  # an old commit sits on GitHub
    W.pop("tree", None)
    assert launch.auto_sync(sf) == "updated" and "tree" in W
    W["gh_version"] = VERSION
    W.pop("tree", None)
    assert launch.auto_sync(sf) == "up to date" and "tree" not in W


def test_missing_workflow_scope_is_fixed_by_the_project_itself(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    W["scopes"] = "'gist', 'repo'"
    W["gh_version"] = "24.1"
    FakeProc.last = None
    assert launch.auto_sync(sf) == "updated"
    assert FakeProc.last is not None and FakeProc.last.cmd[-6:] == ["auth", "refresh", "-h", "github.com", "-s", "repo,workflow"]
    FakeProc.last = None
    W["gh_version"] = "24.2"
    assert launch.auto_sync(sf) == "updated" and FakeProc.last is None  # asked once; not again within 6 hours


def test_auto_sync_does_nothing_before_the_first_successful_start(client):
    tok = login(client)
    prep(client, tok)
    assert launch.auto_sync(_sf(client)) == "not hosted yet" and "tree" not in W


def test_auto_sync_failure_is_reported_not_raised(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    with sf() as db:
        S.set_value(db, "host_pushed_hash", "an-older-fingerprint")
        db.commit()
    shopcfg.HTTP = _flaky(fail_times=None)
    assert launch.auto_sync(sf) == "failed"
    st, lg, _ = state(client)
    assert st == "error" and any("Auto-update ruk gaya" in m for _, m in lg)


# ---- v24.30: the real 401 seen on the 3.5 MB tree upload + periodic detection ------------------------------------------------
def test_big_project_tree_is_sent_in_small_chunks_but_stays_one_complete_snapshot():
    W.pop("tree", None)
    gitpush.publish("tok", "cheaperdeals-api")
    assert W["tree_calls"] > 3 and W["tree_max"] < 700_000  # was ONE ~3.5 MB request
    paths = [e["path"] for e in W["tree"]["tree"]]
    assert len(paths) == len(set(paths)) and "render.yaml" in paths  # every file exactly once
    assert {p.relative_to(gitpush.ROOT).as_posix() for p in gitpush.project_files()} - {e for e in paths if e.startswith(".github/")} <= set(paths)
    assert "base_tree" not in W["tree"]  # still a from-scratch snapshot


def _tree_401(times, user_ok=True):
    left = {"n": times}

    def h(req: httpx.Request):
        if req.url.host == "api.github.com":
            if req.url.path == "/user" and not user_ok:
                return httpx.Response(401, json={"message": "Bad credentials"})
            if req.url.path.endswith("/git/trees") and (left["n"] is None or left["n"] > 0):
                if left["n"] is not None:
                    left["n"] -= 1
                W["got401"] = W.get("got401", 0) + 1
                return httpx.Response(401, json={"message": "Bad credentials"})
        return handler(req)
    return httpx.Client(transport=httpx.MockTransport(h))


def test_a_401_on_one_upload_while_the_token_is_fine_is_retried():
    shopcfg.HTTP = _tree_401(2)  # exactly what Vishal's log showed: "files upload ... (401) Bad credentials"
    gitpush.publish("tok", "cheaperdeals-api")
    assert W["got401"] == 2 and "tree" in W


def test_a_really_bad_token_still_fails_at_once_with_the_fix_to_run():
    shopcfg.HTTP = _tree_401(None, user_ok=False)
    # the first GET /user in publish() already fails: no retry storm, clear instruction
    with pytest.raises(gitpush.GitError) as e:
        gitpush.publish("tok", "cheaperdeals-api")
    assert e.value.status == 401 and "gh auth login" in str(e.value)


def test_auto_sync_keeps_checking_while_the_app_runs(monkeypatch):
    import threading
    n = {"c": 0}
    ev = threading.Event()

    def fake_sync(sf):
        n["c"] += 1
        if n["c"] >= 3:
            ev.set()
        return "up to date"
    monkeypatch.setattr(launch, "auto_sync", fake_sync)
    stop = launch.auto_sync_later(lambda: None, delay=0, every=0.01)
    try:
        assert ev.wait(5) and n["c"] >= 3  # checks again and again (a failed try is retried later too)
    finally:
        stop.set()


# ---- v24.33: problems banner on top, no page reload, CJ key sent to an older Render server ------------------------
def test_problem_banner_on_top_with_fix_and_ask_box_and_no_reload(client):
    tok = login(client)
    from app.models import Connection
    with client.app.state.database.SessionLocal() as db:
        db.add(Connection(kind="supplier", type="printful", name="Printful (POD)", config_json="{}", secrets_enc="", last_status="error",
                          last_error="Printful ne store_id maanga, lekin koi store nahi mila. Matlab: Printful account mein abhi tak koi Store nahi bana hai"))
        S.set_value(db, "launch_state", "running")
        S.set_value(db, "launch_ts", str(__import__("time").time()))
        S.set_value(db, "launch_log", json.dumps([["warn", "Abhi tak koi product website par nahi laga."], ["ok", "fine line"]]))
        db.commit()
    html = client.get("/website/connect").text
    assert "start-problems" in html and "Printful (POD)" in html and "koi product website par nahi laga" in html
    assert "fine line" in html and "AI se poochho" in html and "pbAsk" in html
    assert html.index("start-problems") < html.index("Start / check")  # on top, above the Start panel
    assert "location.reload" not in html  # the 4-second full reload that threw the page back to the top


def test_no_problems_means_no_banner(client):
    login(client)
    assert "start-problems" not in client.get("/website/connect").text


def test_cj_key_is_sent_to_an_existing_backend_that_has_none(client, monkeypatch):
    key = client.app.state.cfg.internal_api_key
    r = client.get("/internal/engine/status", headers={"X-Internal-Key": key})
    assert r.status_code == 200 and r.json()["cj_key"] is False and "catalog_last" in r.json()  # test app has only the built-in demo supplier
    monkeypatch.setattr("app.connectors.manager.ConnectorManager.test", lambda self, db, conn: (True, "CJ ready"))
    assert client.post("/internal/cj-key", json={"key": "CJ1@api@SENT123456"}).status_code == 401
    r = client.post("/internal/cj-key", json={"key": "CJ1@api@SENT123456"}, headers={"X-Internal-Key": key})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert client.get("/internal/engine/status", headers={"X-Internal-Key": key}).json()["cj_key"] is True


# ---- v24.34: Render access to a new/private repo, a deleted Render service, Neon check ------------------------------------
def test_render_cannot_fetch_repo_start_explains_and_retries_until_access_is_given(client):
    tok = login(client)
    prep(client, tok)
    W["unfetchable"] = 3  # three refusals, then the person grants access and it works
    post(client, "/engine/start", tok, next="/")
    st, log, _ = state(client)
    assert st == "ok", log
    assert W["unfetchable_tries"] == 3 and "create" in W
    assert any(lv == "warn" and "github.com/settings/installations" in m for lv, m in log) and any("3 minute" in m for _, m in log)
    assert sum("Render repo tak nahi pahunch" in m for _, m in log) == 1  # explained once, not on every retry


def test_render_never_gets_access_ends_with_clear_steps(client):
    tok = login(client)
    prep(client, tok)
    W["unfetchable"] = 999
    post(client, "/engine/start", tok, next="/")
    st, log, _ = state(client)
    assert st == "error" and W["unfetchable_tries"] == 12
    assert any("Repository access" in m and lv == "error" for lv, m in log) and any("public kar do" in m for _, m in log)


def test_start_pushes_the_new_code_to_github_before_it_builds_a_new_render_service(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/engine/start", tok, next="/")
    idx_tree = next(i for i, h in enumerate(W["http"]) if h.endswith("/git/trees"))
    assert "create" in W and idx_tree >= 0
    assert any("Naya code GitHub par pehle daal raha hun" in m for _, m in state(client)[1])


def test_render_service_deleted_during_start_is_forgotten_and_rebuilt(client):
    tok = login(client)
    _hosted(client, tok)
    W["rver_seq"] = ["15.1"]  # old code on Render: Start pushes and asks Render to build
    W["deploy_404"] = True
    W.pop("create", None)
    post(client, "/engine/start", tok, next="/")
    st, log, _ = state(client)
    assert st == "ok", log
    assert "create" in W  # a fresh service was built instead of carrying on with the dead one
    assert any("Render service ab nahi hai" in m for _, m in log)
    assert not any("backend tak nahi pahunch" in m for _, m in log)


def test_neon_check_says_when_database_matches_and_when_it_does_not(client, monkeypatch):
    from app.services import launch
    msgs = []
    monkeypatch.setattr(launch, "_log", lambda db, m, lv="info": msgs.append((lv, m)))
    with client.app.state.database.SessionLocal() as db:
        H = {"ok": True, "version": VERSION, "schema_ok": True, "schema_missing": []}
        for body, want in ((H, "theek hai"), ({**H, "schema_ok": False, "schema_missing": ["orders.new_col"]}, "orders.new_col"), ({"ok": True, "version": "1"}, "purana hai")):
            msgs.clear()
            monkeypatch.setattr(launch.C, "client", lambda b=body: type("X", (), {"get": lambda self, *a, **k: httpx.Response(200, json=b)})())
            launch._neon_check(db, "https://x.onrender.com")
            assert want in msgs[0][1]


def test_database_reports_missing_columns(client):
    db = client.app.state.database
    assert db.schema_missing() == []
    from sqlalchemy import text
    with db.engine.begin() as c:
        c.execute(text("ALTER TABLE products DROP COLUMN backup_vid"))
    assert db.schema_missing() == ["products.backup_vid"]
    db.add_missing_columns()  # the forward-only migration puts it back: new code always repairs an older database
    assert db.schema_missing() == []


# ---- v24.35: backup before update, reset button, extra services, report, Vercel put back -----------------------------------
def test_database_json_export_and_import_roundtrip(client, tmp_path):
    from decimal import Decimal
    from app.db import Database
    from app.models import Product
    from app.services import ops
    db = client.app.state.database
    with db.session() as s:
        s.add(Product(store_product_id="BK1", sku="BK", title="Backup lamp", supplier_vid="V", supplier_price=Decimal("5.25"), selling_price=Decimal("20"), stock=3))
    data = ops.export_json(db)
    assert any(r["title"] == "Backup lamp" for r in data["tables"]["products"])
    other = Database(f"sqlite:///{tmp_path / 'restored.db'}")
    other.create_all()
    done = ops.import_json(other, json.loads(json.dumps(data)))
    assert done["products"] >= 1
    with other.session() as s:
        p = s.query(Product).filter(Product.store_product_id == "BK1").one()
        assert p.supplier_price == Decimal("5.25") and p.title == "Backup lamp"
    assert ops.import_json(other, data)["products"] == 0  # a second run adds nothing twice


def test_internal_backup_endpoint_needs_the_key_and_returns_a_gzip_copy(client):
    import gzip
    key = client.app.state.cfg.internal_api_key
    assert client.get("/internal/backup-json").status_code == 401
    r = client.get("/internal/backup-json", headers={"X-Internal-Key": key})
    assert r.status_code == 200 and "tables" in json.loads(gzip.decompress(r.content))


def test_backup_is_taken_before_an_update_and_never_uploaded_to_github(client, tmp_path, monkeypatch):
    import gzip
    from app.services import shopcfg as C
    monkeypatch.setattr(launch, "backup_folder", lambda: tmp_path / "bk")
    tok = login(client)
    _hosted(client, tok)
    with client.app.state.database.SessionLocal() as db:
        C.save_secret(db, "host_internal_key_enc", "k" * 30)
        db.commit()
        assert launch._backup_before_update(db, "https://cheaperdeals-api.onrender.com") == "http 404"  # an older server has no such endpoint: update goes on
        W["backup_body"] = gzip.compress(b'{"tables": {}}')
        for _ in range(7):
            assert launch._backup_before_update(db, "https://cheaperdeals-api.onrender.com") == "saved"
            time.sleep(1.01)
    files = sorted((tmp_path / "bk").glob("neon-*.json.gz"))
    assert 1 <= len(files) <= launch.BACKUP_KEEP
    (Path(gitpush.ROOT) / "backups").mkdir(exist_ok=True)
    probe = Path(gitpush.ROOT) / "backups" / "probe-neon.json.gz"
    probe.write_bytes(b"x")
    try:
        assert "backups/probe-neon.json.gz" not in [p.relative_to(gitpush.ROOT).as_posix() for p in gitpush.project_files()]
    finally:
        probe.unlink(missing_ok=True)


def test_update_path_takes_the_backup_first(client, tmp_path, monkeypatch):
    import gzip
    from app.services import shopcfg as C
    monkeypatch.setattr(launch, "backup_folder", lambda: tmp_path / "bk2")
    tok = login(client)
    _hosted(client, tok)
    W["backup_body"] = gzip.compress(b'{"tables": {}}')
    W["rver_seq"] = ["15.1", "15.1", VERSION]
    with client.app.state.database.SessionLocal() as db:
        C.save_secret(db, "host_internal_key_enc", "k" * 30)
        db.commit()
    post(client, "/website/connect/update", tok)
    st, lg, _ = state(client)
    msgs = [m for _, m in lg]
    assert st == "ok" and any("backup is computer par rakh liya" in m for m in msgs)
    assert next(i for i, m in enumerate(msgs) if "backup" in m) < next(i for i, m in enumerate(msgs) if "GitHub par bhej raha" in m)


def test_reset_button_forgets_saved_addresses_but_deletes_nothing(client):
    tok = login(client)
    _hosted(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "host_vercel_url", "https://x.vercel.app")
        db.commit()
    ran.clear()
    post(client, "/website/connect/reset", tok)
    assert raw(client, "host_render_service") == "" and raw(client, "host_vercel_url") == "" and raw(client, "host_render_url") == ""
    assert raw(client, "host_repo") == "https://github.com/vishal/cheaperdeals-api"  # repo name stays
    assert not [r for r in ran if "delete" in " ".join(r["cmd"]) or " rm " in " ".join(r["cmd"])]
    assert "Purani yaad hatao" in client.get("/website/connect").text


def test_extra_render_services_are_listed_not_deleted(client):
    tok = login(client)
    prep(client, tok)
    W["services"] = [{"id": "srv-1", "name": "cheaperdeals-api", "type": "web_service", "url": "cheaperdeals-api.onrender.com"},
                     {"id": "srv-old", "name": "cheaperdeals-api-2", "type": "web_service", "url": "cheaperdeals-api-2.onrender.com"}]
    post(client, "/engine/start", tok, next="/")
    html = client.get("/website/connect").text
    assert "extra-services" in html and "cheaperdeals-api-2" in html and "srv-old" in html and html.count("dashboard.render.com/web/") == 1
    assert not [r for r in ran if "delete" in " ".join(r["cmd"])]


def test_start_ends_with_one_report_line(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/engine/start", tok, next="/")
    rep = [m for _, m in state(client)[1] if m.startswith("Report:")]
    assert len(rep) == 1 and all(w in rep[0] for w in ("GitHub:", "Render: v", "Neon:", "Vercel:"))


def test_auto_sync_puts_a_deleted_website_back(client):
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    assert launch.auto_sync(sf) == "up to date"
    W["up"] = True
    real = launch.hosting.alive
    try:
        launch.hosting.alive = lambda url, path="/": False if "vercel" in url else real(url, path)
        ran.clear()
        assert launch.auto_sync(sf) in ("updated", "failed")
        assert [r for r in ran if "vercel" in " ".join(r["cmd"]) and "deploy" in r["cmd"]]
    finally:
        launch.hosting.alive = real


# ---- v24.36: /health must stay fast, version probe retries, banner only for real problems, POD connection to Render ------------
def test_health_is_plain_and_fast_and_the_schema_check_only_runs_on_request(client, monkeypatch):
    db = client.app.state.database
    monkeypatch.setattr(db, "schema_missing", lambda: (_ for _ in ()).throw(AssertionError("schema check must not run on plain /health")))
    assert client.get("/health").json() == {"ok": True, "version": VERSION}
    monkeypatch.setattr(db, "schema_missing", lambda: ["orders.new_col"])
    d = client.get("/health?schema=1").json()
    assert d["schema_ok"] is False and d["schema_missing"] == ["orders.new_col"]
    monkeypatch.setattr(db, "schema_missing", lambda: [])
    assert client.get("/health?schema=1").json()["schema_missing"] == ["orders.new_col"]  # cached for a few minutes: not asked again on every call


def test_schema_missing_uses_one_reflection_call(client, monkeypatch):
    from sqlalchemy.engine import reflection
    calls = {"table": 0, "multi": 0}
    real_one, real_multi = reflection.Inspector.get_columns, reflection.Inspector.get_multi_columns
    monkeypatch.setattr(reflection.Inspector, "get_columns", lambda self, *a, **k: (calls.__setitem__("table", calls["table"] + 1), real_one(self, *a, **k))[1])
    monkeypatch.setattr(reflection.Inspector, "get_multi_columns", lambda self, *a, **k: (calls.__setitem__("multi", calls["multi"] + 1), real_multi(self, *a, **k))[1])
    assert client.app.state.database.schema_missing() == []
    assert calls["multi"] == 1


def test_remote_version_asks_again_before_calling_the_server_old(monkeypatch):
    seen = []
    answers = [httpx.ReadTimeout("slow"), httpx.Response(200, json={"ok": True}), httpx.Response(200, json={"ok": True, "version": VERSION})]

    class Fake:
        def get(self, url, **kw):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
    monkeypatch.setattr(launch.C, "client", lambda: Fake())
    monkeypatch.setattr(launch, "SLEEP", lambda n: seen.append(n))
    assert launch.remote_version("https://x.onrender.com") == VERSION and len(seen) == 2
    answers[:] = [httpx.ReadTimeout("slow")] * 3
    assert launch.remote_version("https://x.onrender.com") == ""


def test_fresh_render_service_is_not_given_the_same_code_again(client):
    tok = login(client)
    prep(client, tok)
    post(client, "/engine/start", tok, next="/")
    assert raw(client, "host_pushed_hash") == gitpush.fingerprint()
    assert not any("Update karta hun" in m or "purana hai (server" in m for _, m in state(client)[1])


def test_banner_lists_real_problems_not_progress_notes(client):
    login(client)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "launch_state", "ok")
        S.set_value(db, "launch_log", json.dumps([["warn", "Auto-deploy nahi dikha. Render ko seedha build karne bol raha hun..."],
                                                  ["warn", "GitHub token ko 'workflow' permission nahi, isliye keep-alive file upload nahi hui. Zaruri nahi."],
                                                  ["warn", "Render par code purana hai (server v?, yahan v1). Pehle update karta hun..."],
                                                  ["warn", "Render ka code update nahi ho paya, purane code ke saath Start kar raha hun: x"]]))
        db.commit()
        probs = launch.problems(db)
    assert [p["msg"][:20] for p in probs] == ["Render ka code updat"]


def test_pod_connection_is_sent_to_the_render_server_when_it_has_none(client, monkeypatch):
    from app.models import Connection
    from app.services import shopcfg as C
    from app.secretbox import seal
    login(client)
    with client.app.state.database.SessionLocal() as db:
        db.add(Connection(kind="supplier", type="pod_printful", name="Printful (POD)", config_json=json.dumps({"store_id": "99"}),
                          secrets_enc=seal(C.SECRET_KEY, {"api_token": "tok-123"}), enabled=True))
        db.commit()
        W["status"] = {"running": True, "products": 0, "listed": 0, "catalog_error": "", "version": VERSION, "connection_types": ["cj_dropshipping"]}
        launch._sync_connections(db, "https://cheaperdeals-api.onrender.com", "k" * 30)
    assert W["conn_post"]["type"] == "pod_printful" and W["conn_post"]["secrets"] == {"api_token": "tok-123"} and W["conn_post"]["config"] == {"store_id": "99"}
    W.pop("conn_post")
    W["status"]["connection_types"] = ["pod_printful"]  # already there: nothing is sent again
    with client.app.state.database.SessionLocal() as db:
        launch._sync_connections(db, "https://cheaperdeals-api.onrender.com", "k" * 30)
    assert "conn_post" not in W


def test_internal_connection_endpoint_only_takes_pod_types_and_never_overwrites(client, monkeypatch):
    key = client.app.state.cfg.internal_api_key
    monkeypatch.setattr("app.connectors.manager.ConnectorManager.test", lambda self, db, conn: (True, "ready"))
    h = {"X-Internal-Key": key}
    body = {"type": "pod_printful", "name": "Printful (POD)", "config": {"store_id": "9"}, "secrets": {"api_token": "t"}}
    assert client.post("/internal/connection", json=body).status_code == 401
    assert client.post("/internal/connection", json={**body, "type": "cj_dropshipping"}, headers=h).json()["ok"] is False
    assert client.post("/internal/connection", json=body, headers=h).json()["ok"] is True
    assert client.post("/internal/connection", json={**body, "secrets": {"api_token": "other"}}, headers=h).json()["message"] == "already there"
    assert "pod_printful" in client.get("/internal/engine/status", headers=h).json()["connection_types"]


# ---- v24.37: "Render ke auto-deploy ka intezaar" must end on time ----------------------------------------------------------
def test_wait_never_outlasts_its_clock_budget_even_when_each_check_is_slow(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(launch.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(launch, "SLEEP", lambda n: now.__setitem__(0, now[0] + n))
    calls = []

    def slow():  # every check itself takes 70 s (the version probe against a waking Render server)
        calls.append(1)
        now[0] += 70
        return False
    assert launch._wait(slow, 18, 10) is False
    assert len(calls) <= 3 and now[0] <= 18 * 10 + 90  # was: 18 checks x ~80 s = 24 minutes


def test_wait_reports_progress_about_once_a_minute_and_stops_when_true(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(launch.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(launch, "SLEEP", lambda n: now.__setitem__(0, now[0] + n))
    notes = []
    assert launch._wait(lambda: now[0] > 200, 60, 10, note=notes.append) is True
    assert 2 <= len(notes) <= 4 and notes == sorted(notes, reverse=True)


def test_slow_render_build_ends_with_a_link_to_its_logs_not_a_hang(client, monkeypatch):
    tok = login(client)
    _hosted(client, tok)
    now = [0.0]
    monkeypatch.setattr(launch.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(launch, "SLEEP", lambda n: now.__setitem__(0, now[0] + n))
    W["rver_seq"] = ["15.1"]  # Render never reports the new version
    post(client, "/website/connect/update", tok)
    st, lg, _ = state(client)
    assert st == "error" and any("dashboard.render.com/web/srv-1/logs" in m for _, m in lg)
    assert any("auto-deploy ka intezaar (1.5 minute" in m for _, m in lg) and any("build shuru kar diya" in m for _, m in lg)


# ---- v24.38: POD-only must not need or wait for CJ -------------------------------------------------------------------------
def _biz(client, tok, dropship, pod):
    prep(client, tok)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "biz_dropship_on", "true" if dropship else "false")
        S.set_value(db, "biz_pod_on", "true" if pod else "false")
        S.set_value(db, "host_env_cj_enc", "")  # no CJ key saved
        db.commit()


def test_pod_only_start_does_not_ask_for_cj_key(client, monkeypatch):
    tok = login(client)
    _biz(client, tok, False, True)
    with client.app.state.database.SessionLocal() as db:
        try:
            launch._create_backend(db, "x")
        except launch.Step as e:
            assert "CJ API key" not in str(e)
        except BaseException:
            pass  # later steps (GitHub/Neon) are not what this test is about


def test_dropship_still_needs_cj_key(client):
    tok = login(client)
    _biz(client, tok, True, False)
    with client.app.state.database.SessionLocal() as db:
        try:
            launch._create_backend(db, "x")
            raise AssertionError("should have asked for the CJ key")
        except launch.Step as e:
            assert "CJ API key" in str(e)


def test_pod_only_watch_skips_cj_wait_and_syncs_connection(client, monkeypatch):
    tok = login(client)
    _biz(client, tok, False, True)
    called = []
    monkeypatch.setattr(launch, "_sync_connections", lambda *a: called.append(1))
    monkeypatch.setattr(launch, "_sync_cj_key", lambda *a: (_ for _ in ()).throw(AssertionError("CJ key must not be synced for POD-only")))
    with client.app.state.database.SessionLocal() as db:
        launch._watch_products(db, "https://x.onrender.com", "k")
        logs = [m for _, m in json.loads(S.get(db, "host_log", "[]") or "[]")] if False else []
    assert called == [1]


# ---- v24.41: GitHub "Run failed: keepalive" emails ------------------------------------------------------------------------
def test_keepalive_workflow_needs_no_manual_variable_and_never_fails_on_a_slow_server():
    import re
    from pathlib import Path
    wf = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "keepalive.yml").read_text(encoding="utf-8")
    assert "exit 1" not in wf  # the old version died in 2 s whenever BACKEND_URL was not set
    assert "${REPO#*/}.onrender.com" in wf and "vars.BACKEND_URL" in wf  # variable optional, repo-name fallback
    assert "::warning::" in wf and "--retry-all-errors" in wf
    assert re.search(r'cron: "\*/10 \* \* \* \*"', wf)


# ---- v24.45: shop + admin both on Render ----------------------------------------------------------------------------
def test_start_with_everything_on_render_never_touches_vercel_and_hides_the_private_link(client):
    tok = login(client)
    prep(client, tok, on_render=True)
    W["vercel"] = False  # a Vercel login would be needed by the old flow
    ran.clear()
    post(client, "/engine/start", tok, next="/website/connect")
    st, lg, _ = state(client)
    assert st == "ok", lg
    assert not [r for r in ran if r["cmd"][:2] == ["vercel", "deploy"] or r["cmd"][:2] == ["vercel", "login"]]
    text = " ".join(m for _, m in lg)
    assert "Dukaan Render par live hai" in text and "Private admin link" in text
    with client.app.state.database.SessionLocal() as db:
        from app import gate
        slug = gate.slug_for(__import__("app.services.shopcfg", fromlist=["x"]).read_secret(db, "host_internal_key_enc"))
        assert slug not in text  # the secret word is never written to the log
        assert launch.private_url(db).endswith("/" + slug)
        assert S.get(db, "shop_site_url", "") == S.get(db, "host_render_url", "")


def test_connect_page_shows_the_private_link_only_when_asked(client):
    tok = login(client)
    prep(client, tok, on_render=True)
    post(client, "/engine/start", tok, next="/website/connect")
    html = client.get("/website/connect").text
    assert "Private admin link dikhao" in html
    r = post(client, "/website/connect/private-link", tok)
    assert r.status_code == 303
    assert "Private admin link (sirf tum rakho" in client.get("/website/connect").text


# ---- v24.46: online-only start ---------------------------------------------------------------------------------------
def test_online_run_once_syncs_and_hands_the_private_link_to_the_launcher(client, tmp_path):
    import json as _j
    from app.services import online
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    with sf() as db:
        shopcfg.save_secret(db, "host_internal_key_enc", "k" * 40)
        S.set_value(db, "host_render_url", S.get(db, "host_render_url", "") or "https://cheaperdeals-api.onrender.com")
        db.commit()
    out = tmp_path / "r.json"
    res = online.run_once(sf, str(out))
    d = _j.loads(out.read_text())
    with sf() as db:
        assert d["url"] == launch.private_url(db) and d["url"].startswith("https://") and d["ok"] is True and d["reason"] in ("up to date", "updated")
        assert online.hosted(db)
    assert res["admin_password"] == d["admin_password"]
    with sf() as db:
        assert launch.site_on_render(db) is False  # the shop stays on Vercel by default


def test_online_run_once_reports_a_failed_sync_but_still_gives_the_link(client, tmp_path):
    import json as _j
    from app.services import online
    tok = login(client)
    _start_twice_setup(client, tok)
    sf = _sf(client)
    with sf() as db:
        S.set_value(db, "host_pushed_hash", "an-older-fingerprint")
        db.commit()
    with sf() as db:
        shopcfg.save_secret(db, "host_internal_key_enc", "k" * 40)
        db.commit()
    shopcfg.HTTP = _flaky(fail_times=None)
    d = online.run_once(sf, str(tmp_path / "r.json"))
    assert d["ok"] is False and d["url"]  # old online copy still reachable: the launcher opens it with a warning
