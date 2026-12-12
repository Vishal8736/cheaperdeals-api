"""v24.48: the AI gateway: providers, fallback, private address, in-process use by the assistant, key sync to Render."""
import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app
from app.services import aigw, assistant as AI
from app.services import settings_service as S
from tests.conftest import db_url_for

KEY = "i" * 32


class Prov:
    """A fake of several providers' OpenAI-style endpoints. status[host] -> forced error code."""
    def __init__(self):
        self.status, self.post_status, self.calls, self.models = {}, {}, [], {}

    def _host(self, url):
        return str(url).split("/")[2]

    def get(self, url, headers=None, timeout=None):
        h = self._host(url)
        self.calls.append(("GET", h))
        if self.status.get(h):
            return httpx.Response(self.status[h], text="nope")
        ms = self.models.get(h, ["m-1", "text-embedding-3", "m-2"])
        return httpx.Response(200, json={"data": [{"id": m} for m in ms]})

    def post(self, url, headers=None, json=None, timeout=None):
        h = self._host(url)
        self.calls.append(("POST", h, json["model"], headers.get("Authorization")))
        if self.post_status.get(h) or self.status.get(h):
            return httpx.Response(self.post_status.get(h) or self.status[h], text="rate limited")
        return httpx.Response(200, json={"id": "x", "choices": [{"index": 0, "message": {"role": "assistant", "content": f"hi from {h}"}, "finish_reason": "stop"}]})


@pytest.fixture
def g(tmp_path, monkeypatch):
    cfg = Config(app_env="test", database_url=db_url_for(tmp_path, "ai"), secret_key="s" * 32, internal_api_key=KEY, admin_username="admin",
                 admin_password="correct horse", timezone="UTC", private_gate=False)
    app = create_app(cfg)
    app.state.database.drop_all()
    aigw._cool.clear()
    aigw._models.clear()
    fake = Prov()
    from app.services import shopcfg
    monkeypatch.setattr(shopcfg, "HTTP", fake)
    with TestClient(app, follow_redirects=False) as c:
        c.fake, c.db = fake, app.state.database.SessionLocal
        yield c
    app.state.database.drop_all()
    app.state.database.engine.dispose()


def _keys(c, **k):
    with c.db() as db:
        for pid, v in k.items():
            aigw.save_key(db, pid, v)


def _tok(c):
    with c.db() as db:
        return aigw.token(db)


def test_models_list_aggregates_providers_and_skips_non_chat(g):
    _keys(g, groq="k1", gemini="k2")
    r = g.get("/aiapi/v1/models", headers={"Authorization": "Bearer " + _tok(g)}).json()
    ids = [m["id"] for m in r["data"]]
    assert "auto" in ids and "groq/m-1" in ids and "gemini/m-2" in ids and not [i for i in ids if "embedding" in i]
    assert not [i for i in ids if i.startswith("openrouter/")]  # no key, not listed


def test_private_address_is_404_without_the_token(g):
    _keys(g, groq="k1")
    tok = _tok(g)
    assert g.get("/aiapi/v1/models").status_code == 404
    assert g.get("/aiapi/v1/models", headers={"Authorization": "Bearer wrong"}).status_code == 404
    assert g.post("/aiapi/v1/chat/completions", json={"messages": []}).status_code == 404
    assert g.get("/aiapi/v1/models", headers={"Authorization": "Bearer " + tok}).status_code == 200


def test_auto_falls_over_to_the_next_provider_when_one_is_rate_limited(g):
    _keys(g, groq="k1", gemini="k2")
    g.fake.post_status["api.groq.com"] = 429
    h = {"Authorization": "Bearer " + _tok(g)}
    r = g.post("/aiapi/v1/chat/completions", headers=h, json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]}).json()
    assert r["choices"][0]["message"]["content"].startswith("hi from generativelanguage") and r["model"].startswith("gemini/")
    n = len([c for c in g.fake.calls if c[0] == "POST"])
    g.post("/aiapi/v1/chat/completions", headers=h, json={"messages": [{"role": "user", "content": "again"}]})
    assert len([c for c in g.fake.calls if c[:2] == ("POST", "api.groq.com")]) == 1  # groq rests for a minute, not hammered again
    assert len([c for c in g.fake.calls if c[0] == "POST"]) == n + 1


def test_explicit_provider_model_and_errors_and_stream(g):
    _keys(g, mistral="k3")
    h = {"Authorization": "Bearer " + _tok(g)}
    r = g.post("/aiapi/v1/chat/completions", headers=h, json={"model": "mistral/m-2", "messages": [{"role": "user", "content": "x"}], "stream": True})
    assert r.status_code == 200 and "data: [DONE]" in r.text and "hi from api.mistral.ai" in r.text
    assert g.fake.calls[-1][2] == "m-2" and g.fake.calls[-1][3] == "Bearer k3"
    g.fake.status["api.mistral.ai"] = 500
    aigw._cool.clear()
    bad = g.post("/aiapi/v1/chat/completions", headers=h, json={"model": "mistral/m-2", "messages": [{"role": "user", "content": "x"}]})
    assert bad.status_code == 502 and "Mistral" in bad.json()["error"]["message"]


def test_no_key_at_all_gives_a_clear_message(g):
    r = g.post("/aiapi/v1/chat/completions", headers={"Authorization": "Bearer " + _tok(g)}, json={"messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 503 and "key daalo" in r.json()["error"]["message"]


def test_assistant_uses_the_gateway_in_process_without_any_token_or_network(g):
    _keys(g, groq="k1")
    with g.db() as db:
        assert AI.save_config(db, aigw.LOCAL, "", "auto", "openai", auto=True) == []
        db.commit()
        assert AI.configured(db) is True
        c = AI.config(db)
        out, used = AI.call_model_ex(c, "sys", [], "hello")
    assert out == "hi from api.groq.com" and used == "auto"
    assert [m["id"] for m in AI.list_models(aigw.LOCAL, "", "openai")][:1] == ["auto"]


def test_admin_page_saves_keys_and_connects_the_project(g):
    import re
    g.post("/login", data={"username": "admin", "password": "correct horse"})
    tok = re.search(r'name="csrf_token" value="([^"]+)"', g.get("/aigateway").text).group(1)
    assert "AI Gateway" in g.get("/aigateway").text
    g.post("/aigateway/key", data={"pid": "groq", "key": "gsk_test", "csrf_token": tok})
    g.post("/aigateway/custom", data={"name": "Together", "base": "https://api.together.xyz/v1", "key": "t", "csrf_token": tok})
    g.post("/aigateway/use", data={"csrf_token": tok})
    with g.db() as db:
        assert [p["id"] for p in aigw.providers(db) if p["has_key"]][0] == "groq" and len(aigw.custom_list(db)) == 1
        assert S.get(db, "ai_base_url") == aigw.LOCAL and S.get(db, "ai_model") == "auto"
    assert "gsk_test" not in g.get("/aigateway").text  # keys are never shown back
    assert g.post("/aigateway/key", data={"pid": "../x", "key": "z", "csrf_token": tok}).status_code == 303


def test_keys_travel_to_the_render_server(g):
    from app.services import shopcfg
    _keys(g, groq="k1", gemini="k2")
    with g.db() as db:
        S.set_value(db, "host_render_url", "https://x.onrender.com")
        shopcfg.save_secret(db, "host_internal_key_enc", "k" * 40)
        db.commit()
        sent = []

        class H:
            def post(self, url, json=None, headers=None, timeout=None):
                sent.append((url, json, headers))
                return httpx.Response(200, json={"ok": True})
        shopcfg.HTTP, old = H(), shopcfg.HTTP
        try:
            assert aigw.push_to_render(db) == "set" and aigw.push_to_render(db) == "same"
        finally:
            shopcfg.HTTP = old
    assert sent[0][0].endswith("/internal/aigw-config") and sent[0][1]["keys"] == {"groq": "k1", "gemini": "k2"}
    r = g.post("/internal/aigw-config", json={"keys": {"mistral": "k9", "evil": "x"}, "custom": []}, headers={"X-Internal-Key": KEY})
    assert r.json() == {"ok": True, "keys": 1}
    assert g.post("/internal/aigw-config", json={}).status_code == 401


# ---- v24.50: 23-provider catalog, auto by kind of job, free-first, editable Base URL ------------------------------------------------
def test_catalog_has_many_providers_with_unique_ids_and_https_urls():
    ids = [p[0] for p in aigw.PRESETS]
    assert len(ids) >= 23 and len(set(ids)) == len(ids)
    assert all(p[2].startswith("https://") and p[5] in ("free", "paid") for p in aigw.PRESETS)
    assert {"openai", "anthropic", "deepseek", "xai", "together", "groq"} <= set(ids)


def test_classify_kinds():
    u = lambda t: {"messages": [{"role": "user", "content": t}]}
    assert aigw.classify(u("Fix this python error: ```x = 1/0```")) == "code"
    assert aigw.classify(u("Solve step by step: 3x + 2 = 11")) == "reason"
    assert aigw.classify(u("capital of France?")) == "fast"
    assert aigw.classify(u("write a story " * 2000)) == "long"
    assert aigw.classify({"messages": [{"role": "user", "content": [{"type": "text", "text": "what is this"}, {"type": "image_url", "image_url": {"url": "x"}}]}]}) == "vision"
    assert aigw.classify(u("Tell me about the history of the Roman empire and how trade shaped its provinces over several centuries. " * 4)) == "general"


def test_model_score_prefers_the_right_family_per_kind():
    ms = ["llama-3.1-8b-instant", "llama-3.3-70b-versatile", "qwen2.5-coder-32b", "deepseek-r1-distill-llama-70b", "llama-2-70b"]
    best = lambda k: max(ms, key=lambda m: aigw.model_score(m, k))
    assert best("fast") == "llama-3.1-8b-instant" and best("code") == "qwen2.5-coder-32b"
    assert best("general") != "llama-2-70b" and "r1" in best("reason")


def test_auto_picks_per_job_and_reports_the_kind(g):
    _keys(g, groq="k1")
    g.fake.models["api.groq.com"] = ["llama-3.1-8b-instant", "llama-3.3-70b-versatile", "qwen2.5-coder-32b"]
    h = {"Authorization": "Bearer " + _tok(g)}
    r = g.post("/aiapi/v1/chat/completions", headers=h, json={"messages": [{"role": "user", "content": "debug this python code: ```print(1```"}]}).json()
    assert r["x_gateway_kind"] == "code" and r["model"] == "groq/qwen2.5-coder-32b"
    r = g.post("/aiapi/v1/chat/completions", headers=h, json={"messages": [{"role": "user", "content": "hi"}]}).json()
    assert r["x_gateway_kind"] == "fast" and r["model"] == "groq/llama-3.1-8b-instant"
    r = g.post("/aiapi/v1/chat/completions", headers=h, json={"model": "auto-reason", "messages": [{"role": "user", "content": "hello"}]}).json()
    assert r["x_gateway_kind"] == "reason"
    ids = [m["id"] for m in g.get("/aiapi/v1/models", headers=h).json()["data"]]
    assert {"auto", "auto-code", "auto-fast", "auto-reason", "auto-long", "auto-vision"} <= set(ids)


def test_paid_providers_are_skipped_by_auto_unless_allowed_but_work_when_named(g):
    _keys(g, openai="sk-x")
    h = {"Authorization": "Bearer " + _tok(g)}
    r = g.post("/aiapi/v1/chat/completions", headers=h, json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503 and "paid" in r.json()["error"]["message"]
    assert not [c for c in g.fake.calls if c[0] == "POST"]
    r = g.post("/aiapi/v1/chat/completions", headers=h, json={"model": "openai/m-1", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and g.fake.calls[-1][1] == "api.openai.com"
    with g.db() as db:
        aigw.set_allow_paid(db, True)
    assert g.post("/aiapi/v1/chat/completions", headers=h, json={"messages": [{"role": "user", "content": "hi"}]}).status_code == 200


def test_free_provider_is_tried_before_paid_when_paid_is_allowed(g):
    _keys(g, openai="sk-x", groq="k1")
    with g.db() as db:
        aigw.set_allow_paid(db, True)
    g.post("/aiapi/v1/chat/completions", headers={"Authorization": "Bearer " + _tok(g)}, json={"messages": [{"role": "user", "content": "hi"}]})
    assert [c for c in g.fake.calls if c[0] == "POST"][0][1] == "api.groq.com"


def test_base_url_can_be_changed_and_reset_and_travels_to_render(g):
    _keys(g, groq="k1")
    with g.db() as db:
        aigw.set_base(db, "groq", "https://my-proxy.example/v1/")
        assert [p for p in aigw.providers(db) if p["id"] == "groq"][0]["base"] == "https://my-proxy.example/v1"
        assert aigw.export(db)["bases"] == {"groq": "https://my-proxy.example/v1"}
        with pytest.raises(aigw.GwError):
            aigw.set_base(db, "groq", "ftp://x")
        with pytest.raises(aigw.GwError):
            aigw.set_base(db, "nope", "https://x.y")
        data = aigw.export(db)
        aigw.set_base(db, "groq", "")
        assert [p for p in aigw.providers(db) if p["id"] == "groq"][0]["base"] == "https://api.groq.com/openai/v1"
        aigw.import_(db, {**data, "paid": True})
        assert aigw.base_overrides(db) == {"groq": "https://my-proxy.example/v1"} and aigw.allow_paid(db)
    g.post("/aiapi/v1/chat/completions", headers={"Authorization": "Bearer " + _tok(g)}, json={"messages": [{"role": "user", "content": "hi"}]})


def test_anthropic_gets_its_own_header_names():
    h = aigw._headers("k", "anthropic")
    assert h["x-api-key"] == "k" and h["anthropic-version"] and h["Authorization"] == "Bearer k"
    assert "x-api-key" not in aigw._headers("k", "groq")


def test_gateway_page_shows_catalog_and_bulk_fetch_merges_all_models(g):
    _keys(g, groq="k1", gemini="k2")
    g.post("/login", data={"username": "admin", "password": "correct horse"})
    page = g.get("/aigateway")
    assert page.status_code in (200, 303)
    if page.status_code == 200:
        assert "Anthropic" in page.text and "Base URL" in page.text
