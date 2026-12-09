"""v24.25: advanced MCP (Model Context Protocol) server. "Start MCP server" on /mcp gives a public MCP URL +
a Bearer token; pointing an MCP client (Claude Code) at it unlocks a curated, deliberately restricted tool set
(see services/mcpserver.py for the full design/security notes). Tests here run a real protocol handshake
(starlette's TestClient, same as the official SDK's own tests do) against the actual mounted endpoint - not a
real `claude mcp add` connection from a real Claude Code session, since none is available in this sandbox."""
from __future__ import annotations

import re

import pytest

from app.services import mcpserver as M
from app.services import settings_service as S
from tests.test_web import client, web_cfg  # noqa: F401


def login(c) -> str:
    r = c.post("/login", data={"username": "admin", "password": "correct horse"})
    assert r.status_code == 303
    return csrf(c)


def csrf(c) -> str:
    m = re.search(r'X-CSRF-Token": "([^"]+)"', c.get("/").text)
    assert m, "csrf token missing from page"
    return m.group(1)


def start_mcp(c, tok: str) -> str:
    r = c.post("/mcp/start", data={"csrf_token": tok})
    assert r.status_code == 200
    m = re.search(r'margin-top:\.25rem">([^<]+)</div>', r.text)
    assert m, "token not shown on the start response"
    return m.group(1).strip()


RPC_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(c, token: str, method: str, params=None, id_: int = 1):
    hdrs = {**RPC_HEADERS, "Authorization": f"Bearer {token}"}
    return c.post(f"{M.MOUNT_PATH}/", json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}, headers=hdrs)


def handshake(c, token: str):
    r = rpc(c, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r.status_code == 200
    hdrs = {**RPC_HEADERS, "Authorization": f"Bearer {token}"}
    r2 = c.post(f"{M.MOUNT_PATH}/", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=hdrs)
    assert r2.status_code == 202


def call_tool(c, token: str, name: str, arguments=None):
    """Parses a tools/call result. FastMCP's `content` is one text item per *list element* for a list-returning
    tool (so content[0] is only the whole answer for a dict-returning tool) - structuredContent.result is the
    reliable, correctly-typed value for list[...] returns, confirmed by inspecting real responses from this
    project's own tools (list_orders/list_approvals/list_connections) before relying on it here."""
    r = rpc(c, token, "tools/call", {"name": name, "arguments": arguments or {}})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert not res.get("isError"), res
    sc = res.get("structuredContent")
    if isinstance(sc, dict) and set(sc.keys()) == {"result"}:
        return sc["result"]
    content = res.get("content") or []
    if len(content) == 1:
        import json as _json
        return _json.loads(content[0]["text"])
    return [item["text"] for item in content]


# ---- on/off + token lifecycle ------------------------------------------------------------------
def test_mcp_endpoint_404_when_off_and_requires_login_page(client):
    r = client.get("/mcp")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    r = client.post(f"{M.MOUNT_PATH}/", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert r.status_code == 404


def test_start_shows_token_once_then_masks_it(client):
    tok = login(client)
    r = client.get("/mcp")
    assert r.status_code == 200 and "MCP server" in r.text
    token = start_mcp(client, tok)
    assert token.startswith("mcp_") and len(token) > 20
    r = client.get("/mcp")  # a normal reload never shows the plaintext token again
    assert token not in r.text


def test_wrong_or_missing_token_is_401_correct_token_is_200(client):
    tok = login(client)
    token = start_mcp(client, tok)
    r = client.post(f"{M.MOUNT_PATH}/", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                     headers=RPC_HEADERS)  # no Authorization header at all
    assert r.status_code == 401
    r = rpc(client, "wrong-token", "initialize")
    assert r.status_code == 401
    r = rpc(client, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r.status_code == 200


def test_regenerate_invalidates_the_old_token_immediately(client):
    tok = login(client)
    old = start_mcp(client, tok)
    r = client.post("/mcp/regenerate", data={"csrf_token": tok})
    assert r.status_code == 200
    new = re.search(r'margin-top:\.25rem">([^<]+)</div>', r.text).group(1).strip()
    assert new != old
    assert rpc(client, old, "initialize").status_code == 401
    r = rpc(client, new, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r.status_code == 200


def test_stop_turns_it_back_to_404(client):
    tok = login(client)
    token = start_mcp(client, tok)
    assert rpc(client, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}).status_code == 200
    r = client.post("/mcp/stop", data={"csrf_token": tok})
    assert r.status_code == 303
    r = client.post(f"{M.MOUNT_PATH}/", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}, headers={**RPC_HEADERS, "Authorization": f"Bearer {token}"})
    assert r.status_code == 404


# ---- tool registry: shape + the curated/excluded surface ---------------------------------------
def test_tools_list_matches_the_curated_set_and_excludes_anything_dangerous(client):
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    r = rpc(client, token, "tools/list")
    names = {t["name"] for t in r.json()["result"]["tools"]}
    expected = {"get_dashboard", "list_orders", "get_order", "list_approvals", "get_pnl", "get_settings",
                "list_connections", "get_business_switchboard", "list_jobs", "list_settings_keys",
                "approve_order", "reject_order", "pause_engine", "resume_engine", "start_engine",
                "set_business_on", "set_setting", "run_job", "go_live", "go_rehearsal",
                # v24.33 wide toolbox
                "about_this_system", "get_version", "get_health", "get_diagnostics", "get_activity_report", "list_products", "get_product", "update_product",
                "set_product_active", "retry_order", "cancel_order", "add_order_note", "order_history", "test_connection",
                "set_connection_enabled", "set_default_supplier", "list_alerts", "resolve_alert", "recent_agent_events"}
    assert names == expected
    forbidden_words = ("shell", "sql", "exec", "deploy", "push", "secret_value", "raw_secret")
    for n in names:
        assert not any(w in n.lower() for w in forbidden_words), n


def _db(client):
    """A session on the SAME database the client's own app (and its MCP tools) use - never the unrelated
    db/rt/product/supplier fixtures from tests/conftest.py, which point at a completely different database."""
    return client.app.state.database.SessionLocal()


def test_get_settings_never_returns_a_secret(client):
    from app.services import shopcfg as C
    s = _db(client)
    C.save_secret(s, "youtube_api_key", "AIzaSuperSecret")
    s.commit()
    s.close()
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "get_settings")
    blob = str(out)
    assert "AIzaSuperSecret" not in blob
    assert "youtube_api_key" not in out


def test_list_connections_never_returns_secrets_enc_or_config_json(client):
    from app.models import Connection
    s = _db(client)
    s.add(Connection(kind="supplier", type="cj_dropshipping", name="CJ", config_json='{"x":1}', secrets_enc="encrypted-blob-should-never-leak"))
    s.commit()
    s.close()
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "list_connections")
    assert out and all("secrets_enc" not in row and "config_json" not in row for row in out)
    assert "encrypted-blob-should-never-leak" not in str(out)


def test_set_setting_rejects_anything_not_on_the_allowlist_and_anything_secret_ish(client):
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    for bad_key in ("vps_secret_enc", "art_api_key", "admin_password_hash", "secret_key", "mcp_token_enc"):
        out = call_tool(client, token, "set_setting", {"key": bad_key, "value": "x"})
        assert "error" in out, bad_key
    out = call_tool(client, token, "set_setting", {"key": "markup_pct", "value": "42"})
    assert out == {"key": "markup_pct", "value": "42"}


def test_run_job_only_accepts_a_real_scheduled_job_name(client):
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "run_job", {"job_name": "rm -rf /"})
    assert "error" in out
    out = call_tool(client, token, "list_jobs")
    assert "heartbeat" in out
    out = call_tool(client, token, "run_job", {"job_name": "heartbeat"})
    assert "error" not in out


# ---- tool behaviour -------------------------------------------------------------------------
def test_get_dashboard_reflects_engine_state(client):
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "get_dashboard")
    assert out["paused"] is False  # test env defaults to not-paused (a real install defaults to paused until Start is pressed)
    assert "businesses" in out and "focus" in out


def test_engine_start_pause_resume_via_mcp(client):
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "start_engine")
    assert out == {"started": True}
    assert call_tool(client, token, "get_dashboard")["paused"] is False
    out = call_tool(client, token, "pause_engine")
    assert out == {"paused": True}
    assert call_tool(client, token, "get_dashboard")["paused"] is True
    out = call_tool(client, token, "resume_engine")
    assert out == {"paused": False}


def test_set_business_on_rejects_unknown_key_and_flips_a_real_one(client):
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "set_business_on", {"key": "crypto_scam", "on": True})
    assert "error" in out
    out = call_tool(client, token, "set_business_on", {"key": "pod", "on": True})
    assert out == {"key": "pod", "on": True, "ok": True}
    assert call_tool(client, token, "get_dashboard")["businesses"]["pod"] is True


def test_go_live_requires_a_shipping_method_then_go_rehearsal_reverts(client):
    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "go_live")
    assert "error" in out  # no default_logistic_name set yet
    call_tool(client, token, "set_setting", {"key": "default_logistic_name", "value": "AUTO"})
    out = call_tool(client, token, "go_live")
    assert out == {"dry_run": False}
    out = call_tool(client, token, "go_rehearsal")
    assert out == {"dry_run": True}


def _make_pending_order(client, order_id: str, vid: str = "VID-1") -> int:
    """Inserts a Product + an order that needs approval, directly into the client app's own database/runtime
    (never the unrelated db/rt/product fixtures from tests/conftest.py - see _db() above)."""
    from decimal import Decimal
    from app.models import Product
    from app.services import orders as O
    from tests.conftest import make_norm
    s = _db(client)
    s.add(Product(title="Mug", store_product_id=order_id + "-P", sku=order_id + "-SKU", supplier_vid=vid,
                   supplier_price=Decimal("5.00"), selling_price=Decimal("50.00"), stock=10))
    S.set_value(s, "approval_threshold", "1")  # force every order to need approval
    s.commit()
    norm = make_norm(order_id, unit="50.00", pid=order_id + "-P")
    order, created, reason = O.intake(s, norm)
    assert created, reason
    res = O.process_order(s, client.app.state.rt, order.id)
    assert res["outcome"] == "needs_approval", res
    s.commit()
    oid = order.id
    s.close()
    return oid


def test_approve_reject_order_via_mcp(client):
    order_id = _make_pending_order(client, "ORD-1")

    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)

    out = call_tool(client, token, "get_order", {"order_id": 999999})
    assert "error" in out

    approvals = call_tool(client, token, "list_approvals")
    assert len(approvals) == 1 and approvals[0]["order_id"] == order_id

    out = call_tool(client, token, "approve_order", {"order_id": order_id})
    assert out.get("outcome") in {"submitted", "dry_run_submitted"}, out
    assert call_tool(client, token, "list_approvals") == []

    detail = call_tool(client, token, "get_order", {"order_id": order_id})
    assert detail["id"] == order_id and "items" in detail and "tracking" in detail


def test_reject_order_stores_reason_as_an_internal_note_never_shown_to_customer(client):
    order_id = _make_pending_order(client, "ORD-2")

    tok = login(client)
    token = start_mcp(client, tok)
    handshake(client, token)
    out = call_tool(client, token, "reject_order", {"order_id": order_id, "reason": "looks fraudulent"})
    assert out.get("outcome") == "cancelled", out
    from app.models import Order
    s = _db(client)
    o = s.get(Order, order_id)
    assert "looks fraudulent" in o.note
    s.close()


# ---- v24.31: one-link connect --------------------------------------------------------------------------------
def test_one_link_connect_works_without_any_header(client):
    tok = login(client)
    token = start_mcp(client, tok)
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    r = client.post(f"{M.MOUNT_PATH}/?key={token}", json=body, headers=RPC_HEADERS)  # exactly what `claude mcp add ... "URL?key=TOKEN"` makes the client call
    assert r.status_code == 200 and r.json()["result"]["serverInfo"]
    assert client.post(f"{M.MOUNT_PATH}/?key=wrong", json=body, headers=RPC_HEADERS).status_code == 401
    assert client.post(f"{M.MOUNT_PATH}/", json=body, headers=RPC_HEADERS).status_code == 401  # still closed without either


def test_start_page_shows_ready_command_link_and_bat_once(client):
    tok = login(client)
    r = client.post("/mcp/start", data={"csrf_token": tok})
    token = re.search(r'margin-top:\.25rem">([^<]+)</div>', r.text).group(1).strip()
    assert 'claude mcp add --scope user --transport http aio-business "' in r.text and f"?key={token}" in r.text
    assert "aio-claude-code-connect.bat" in r.text and "Command copy karo" in r.text
    assert "--header" not in re.search(r'<pre id="mcp-cmd".*?</pre>', r.text, re.S).group(0)  # the command that had tripped PowerShell quoting is gone
    import html as _h
    from urllib.parse import unquote
    href = _h.unescape(re.search(r'href="data:text/plain;charset=utf-8,([^"]+)"', r.text).group(1))
    bat = unquote(href)
    assert bat.startswith("@echo off\r\n") and f"?key={token}" in bat and "claude mcp list" in bat  # the download decodes to the real .bat
    page = client.get("/mcp").text  # a reload shows none of it again
    assert token not in page and "mcp-cmd" not in page and "YOUR_TOKEN" in page


def test_connect_helpers_and_bat_file():
    cmd = M.connect_command("https://x.onrender.com/mcpapi/", "mcp_abc-DEF_123")
    assert cmd == 'claude mcp add --scope user --transport http aio-business "https://x.onrender.com/mcpapi/?key=mcp_abc-DEF_123"'
    bat = M.connect_bat("https://x.onrender.com/mcpapi/", "mcp_abc-DEF_123")
    assert bat.count("\r\n") == bat.count("\n") and "mcp remove aio-business --scope user" in bat and cmd in bat and "claude mcp list" in bat and bat.rstrip().endswith("pause")


def test_log_redaction_hides_the_key_in_the_url():
    from app.services import diag
    assert "mcp_SECRETVALUE" not in diag.redact("POST /mcpapi/?key=mcp_SECRETVALUE HTTP/1.1")


# ---- v24.33: the wide toolbox ------------------------------------------------------------------------------------
def _mk_product(client, **kw):
    from decimal import Decimal
    from app.models import Product
    s = _db(client)
    p = Product(title=kw.get("title", "Lamp"), store_product_id=kw.get("sid", "WP1"), sku="WSKU", supplier_vid="V1",
                supplier_price=Decimal("5.00"), selling_price=Decimal("20.00"), stock=9)
    s.add(p)
    s.commit()
    pid = p.id
    s.close()
    return pid


def test_product_tools_list_get_update_and_toggle(client):
    pid = _mk_product(client)
    token = start_mcp(client, login(client))
    handshake(client, token)
    rows = call_tool(client, token, "list_products", {"query": "lamp"})
    assert [r["id"] for r in rows] == [pid]
    assert call_tool(client, token, "get_product", {"product_id": pid})["selling_price"] == "20.00"
    assert "error" in call_tool(client, token, "update_product", {"product_id": pid})  # nothing to change
    assert "error" in call_tool(client, token, "update_product", {"product_id": pid, "selling_price": "-3"})
    assert "error" in call_tool(client, token, "update_product", {"product_id": pid, "selling_price": "abc"})
    out = call_tool(client, token, "update_product", {"product_id": pid, "selling_price": "24.50", "title": "Desk Lamp", "min_margin_pct": "30"})
    assert out["product"]["selling_price"] == "24.50" and out["product"]["title"] == "Desk Lamp" and out["product"]["min_margin_pct"] == "30"
    assert "error" in call_tool(client, token, "update_product", {"product_id": pid, "backup_connection_id": "999"})  # not a supplier connection
    assert call_tool(client, token, "set_product_active", {"product_id": pid, "active": False})["active"] is False
    assert [r["id"] for r in call_tool(client, token, "list_products", {"only": "inactive"})] == [pid]
    assert call_tool(client, token, "list_products", {"only": "active"}) == []
    assert "error" in call_tool(client, token, "get_product", {"product_id": 99999})


def test_order_tools_retry_cancel_note_history(client):
    oid = _make_pending_order(client, "ORD-W1")
    token = start_mcp(client, login(client))
    handshake(client, token)
    assert call_tool(client, token, "add_order_note", {"order_id": oid, "note": "customer called"}) == {"ok": True}
    assert "error" in call_tool(client, token, "add_order_note", {"order_id": oid, "note": "  "})
    assert "error" in call_tool(client, token, "add_order_note", {"order_id": 999999, "note": "x"})
    assert "customer called" in call_tool(client, token, "get_order", {"order_id": oid}).get("note", "")
    assert call_tool(client, token, "retry_order", {"order_id": oid})["outcome"] == "not_retryable"  # waiting for approval, not failed
    assert call_tool(client, token, "cancel_order", {"order_id": oid})["outcome"] == "cancelled"
    hist = call_tool(client, token, "order_history", {"order_id": oid})
    assert any(h["action"] == "cancelled" and h["actor"] == "mcp" for h in hist)
    assert "error" in call_tool(client, token, "cancel_order", {"order_id": 999999})


def test_connection_alert_and_observability_tools_never_leak_secrets(client):
    from app.models import Alert, Connection
    s = _db(client)
    c1 = Connection(kind="supplier", type="cj_dropshipping", name="CJ", config_json="{}", secrets_enc="enc-SHOULD-NOT-LEAK", enabled=True)
    c2 = Connection(kind="supplier", type="cj_dropshipping", name="CJ2", config_json="{}", secrets_enc="", enabled=True)
    s.add_all([c1, c2, Alert(level="error", source="t", message="boom")])
    s.commit()
    a_id = s.query(Alert).first().id
    i1, i2 = c1.id, c2.id
    s.close()
    token = start_mcp(client, login(client))
    handshake(client, token)
    assert call_tool(client, token, "set_connection_enabled", {"connection_id": i2, "enabled": False})["enabled"] is False
    assert "error" in call_tool(client, token, "set_default_supplier", {"connection_id": i2})  # switched off
    assert call_tool(client, token, "set_default_supplier", {"connection_id": i1})["default"] is True
    assert "error" in call_tool(client, token, "test_connection", {"connection_id": 99999})
    assert [a["id"] for a in call_tool(client, token, "list_alerts")] == [a_id]
    assert call_tool(client, token, "resolve_alert", {"alert_id": a_id})["resolved"] is True
    assert call_tool(client, token, "list_alerts") == []
    blob = str([call_tool(client, token, n) for n in ("about_this_system", "get_version", "get_health", "recent_agent_events", "list_connections")])
    blob += str(call_tool(client, token, "get_diagnostics", {"hours": 1}))
    assert "enc-SHOULD-NOT-LEAK" not in blob
    assert "AIO Autonomous" in blob and "not_available_on_purpose" in blob
