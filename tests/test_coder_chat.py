"""v24.14: the IDE tab's "jaise Claude Code" chat (services/coder.py's chat_turn()/recent_chat_changes(), the
/coder/chat route) - a free-form prompt writes real project files IMMEDIATELY (no Accept click), unlike every
other path in services/coder.py. Its own, additional safety net is the thing most worth proving with tests: one
test run per turn that actually wrote something, and an auto-revert of every file that turn touched when (and
ONLY when) that run comes back with an EXPLICIT failure - never on an inconclusive/timed-out result."""
from __future__ import annotations

import pytest

from app.models import CodeSuggestion
from app.services import assistant as AI
from app.services import coder as CODER
from app.services import codeaccess
from app.services import ide as IDE
from app.services import settings_service as S
from tests.test_web import client, web_cfg, login  # noqa: F401


def _fake_project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pkgfile.py").write_text("VALUE = 1\n", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "inner.py").write_text("X = 2\n", encoding="utf-8")
    return root


def post_json(c, url, tok, body):
    return c.post(url, json=body, headers={"X-CSRF-Token": tok})


@pytest.fixture(autouse=True)
def _reset_codeaccess_file_cache():
    """Several tests below monkeypatch codeaccess.ROOT to a tmp fake project; chat_turn()'s create_file/revert
    paths (ide.create/ide.delete) then call codeaccess.files(refresh=True) against that TMP root, which refreshes
    codeaccess's own module-level file-list CACHE - a separate, longer-lived thing from the ROOT attribute itself.
    monkeypatch restores ROOT when a test ends, but does not know about that cache, so without this fixture the
    next test FILE to run (e.g. test_companion.py) could see a stale file list built from this file's own tmp
    projects instead of the real one. Rather than rely on exactly when monkeypatch's own finalizer runs relative
    to this one (observed to vary - sometimes before, sometimes after this fixture's teardown), capture the REAL
    root up front and unconditionally put it back before refreshing - safe and correct either way."""
    real_root = codeaccess.ROOT
    yield
    codeaccess.ROOT = real_root
    codeaccess.files(refresh=True)


def _ready(monkeypatch):
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})


# ---- basic validation, no AI call made ---------------------------------------------------------
def test_chat_turn_rejects_empty_message(db, monkeypatch, tmp_path):
    _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", tmp_path / "proj")
    _ready(monkeypatch)
    res = CODER.chat_turn(db, object(), "test-model", "   ", [])
    assert res["ok"] is False and "likho" in res["error"]


def test_chat_turn_requires_a_configured_model(db, monkeypatch):
    monkeypatch.setattr(AI, "configured", lambda db: False)
    res = CODER.chat_turn(db, object(), "", "kuch karo", [])
    assert res["ok"] is False and "AI Models" in res["error"]


# ---- a successful edit, tests pass, nothing reverted -------------------------------------------
def test_chat_turn_edits_an_existing_file_and_keeps_it_when_tests_pass(db, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    _ready(monkeypatch)

    def fake_agentic(c, model, system, message, tools, executor, max_steps=CODER.CHAT_MAX_STEPS):
        out = executor("edit_file", {"file": "pkgfile.py", "why": "value badla", "find": "VALUE = 1", "replace": "VALUE = 99"})
        assert out == "Save ho gaya."
        return "Kaam ho gaya - VALUE ko 99 kar diya.", []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)
    monkeypatch.setattr(CODER, "run_tests", lambda timeout=CODER.TEST_TIMEOUT: {"ok": True, "summary": "3 passed"})

    res = CODER.chat_turn(db, object(), "test-model", "VALUE ko 99 kar do", [])
    assert res["ok"] is True
    assert res["reverted"] is False
    assert res["test_summary"] == "3 passed"
    assert "99" in res["reply"]
    assert len(res["changes"]) == 1 and res["changes"][0]["status"] == "applied"
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 99\n"

    rows = db.query(CodeSuggestion).filter(CodeSuggestion.agent == "chat").all()
    assert len(rows) == 1
    assert rows[0].status == "applied" and rows[0].file == "pkgfile.py" and rows[0].test_summary == "3 passed"
    assert S.get(db, "coder_last_test_ok", "") == "true"


def test_chat_turn_creates_a_brand_new_file(db, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    _ready(monkeypatch)

    def fake_agentic(c, model, system, message, tools, executor, max_steps=CODER.CHAT_MAX_STEPS):
        executor("create_file", {"file": "fresh.py", "why": "nayi file", "content": "Y = 5\n"})
        return "Nayi file bana di.", []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)
    monkeypatch.setattr(CODER, "run_tests", lambda timeout=CODER.TEST_TIMEOUT: {"ok": True, "summary": "ok"})

    res = CODER.chat_turn(db, object(), "test-model", "ek nayi file banao", [])
    assert res["ok"] is True and res["changes"][0]["status"] == "applied"
    assert (root / "fresh.py").read_text(encoding="utf-8") == "Y = 5\n"


# ---- the central safety guarantee: explicit test failure reverts EVERYTHING this turn touched --
def test_chat_turn_auto_reverts_edit_and_new_file_on_explicit_test_failure(db, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    _ready(monkeypatch)

    def fake_agentic(c, model, system, message, tools, executor, max_steps=CODER.CHAT_MAX_STEPS):
        executor("edit_file", {"file": "pkgfile.py", "why": "value badla", "find": "VALUE = 1", "replace": "VALUE = 999"})
        executor("create_file", {"file": "broken.py", "why": "naya feature", "content": "this breaks tests\n"})
        return "Dono kaam kar diye.", []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)
    monkeypatch.setattr(CODER, "run_tests", lambda timeout=CODER.TEST_TIMEOUT: {"ok": False, "summary": "1 failed"})

    res = CODER.chat_turn(db, object(), "test-model", "ye dono karo", [])
    assert res["ok"] is True  # the CHAT TURN succeeded; it is the applied CHANGES that got reverted
    assert res["reverted"] is True
    assert all(ch["status"] == "reverted" for ch in res["changes"])

    # the edited file is back to its exact original content...
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    # ...and the brand-new file this turn created no longer exists at all
    assert not (root / "broken.py").exists()

    rows = db.query(CodeSuggestion).filter(CodeSuggestion.agent == "chat").order_by(CodeSuggestion.id).all()
    assert len(rows) == 2
    assert all(r.status == "reverted" for r in rows)
    assert S.get(db, "coder_last_test_ok", "") == "false"


def test_chat_turn_does_not_revert_on_an_inconclusive_test_result(db, monkeypatch, tmp_path):
    """ok=None means 'couldn't tell' (e.g. a timeout) - NOT a failure, so nothing is reverted, unlike ok=False."""
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    _ready(monkeypatch)

    def fake_agentic(c, model, system, message, tools, executor, max_steps=CODER.CHAT_MAX_STEPS):
        executor("edit_file", {"file": "pkgfile.py", "why": "value badla", "find": "VALUE = 1", "replace": "VALUE = 42"})
        return "Badal diya.", []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)
    monkeypatch.setattr(CODER, "run_tests", lambda timeout=CODER.TEST_TIMEOUT: {"ok": None, "summary": "timeout ho gaya"})

    res = CODER.chat_turn(db, object(), "test-model", "value badal do", [])
    assert res["ok"] is True and res["reverted"] is False
    assert res["changes"][0]["status"] == "applied"
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 42\n"


def test_chat_turn_skips_the_test_run_entirely_when_nothing_was_written(db, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    _ready(monkeypatch)
    called = []

    def fake_agentic(c, model, system, message, tools, executor, max_steps=CODER.CHAT_MAX_STEPS):
        executor("read_file", {"path": "pkgfile.py"})
        return "Ye file abhi aisi dikhti hai: VALUE = 1", []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)
    monkeypatch.setattr(CODER, "run_tests", lambda timeout=CODER.TEST_TIMEOUT: called.append(1) or {"ok": True, "summary": "x"})

    res = CODER.chat_turn(db, object(), "test-model", "ye file dikhao", [])
    assert res["ok"] is True
    assert res["changes"] == []
    assert res["test_summary"] == ""
    assert not called  # run_tests must never have been called - no write happened this turn


def test_chat_turn_edit_file_fails_safely_when_find_text_does_not_match(db, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    _ready(monkeypatch)

    def fake_agentic(c, model, system, message, tools, executor, max_steps=CODER.CHAT_MAX_STEPS):
        executor("edit_file", {"file": "pkgfile.py", "why": "x", "find": "VALUE = 404", "replace": "VALUE = 5"})
        return "Koshish ki.", []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)

    res = CODER.chat_turn(db, object(), "test-model", "value badlo", [])
    assert res["ok"] is True
    assert res["changes"][0]["status"] == "failed" and res["changes"][0]["match_ok"] is False
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\n"  # untouched


def test_chat_turn_folds_prior_history_into_the_single_message_string(db, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    _ready(monkeypatch)
    seen = {}

    def fake_agentic(c, model, system, message, tools, executor, max_steps=CODER.CHAT_MAX_STEPS):
        seen["message"] = message
        return "theek hai", []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)

    history = [{"role": "user", "text": "pehle ye bata do ki kya hai"}, {"role": "ai", "text": "ye ek chhota project hai"}]
    CODER.chat_turn(db, object(), "test-model", "ab isko badlo", history)
    assert "pehle ye bata do ki kya hai" in seen["message"]
    assert "ye ek chhota project hai" in seen["message"]
    assert "ab isko badlo" in seen["message"]


# ---- recent_chat_changes(): the chat panel's own persistent history --------------------------
def test_recent_chat_changes_returns_only_chat_rows_oldest_first_within_the_limit(db):
    db.add(CodeSuggestion(agent="intake", skill="bug", file="x.py", why="not chat", status="applied"))
    for i in range(5):
        db.add(CodeSuggestion(agent="chat", skill="chat", file=f"f{i}.py", why=f"change {i}", status="applied"))
    db.commit()
    out = CODER.recent_chat_changes(db, limit=3)
    assert [r.file for r in out] == ["f2.py", "f3.py", "f4.py"]  # last 3, oldest-first


# ---- router: POST /coder/chat -------------------------------------------------------------------
def test_coder_chat_route_requires_csrf(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    login(client)
    r = client.post("/coder/chat", json={"message": "kuch karo"})
    assert r.status_code == 403


def test_coder_chat_route_passes_saved_model_and_open_file_through(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    captured = {}

    def fake_chat_turn(db, cfg, model, message, history):
        captured["model"] = model
        captured["message"] = message
        captured["history"] = history
        return {"ok": True, "error": "", "reply": "done", "changes": [], "test_summary": "", "reverted": False}
    monkeypatch.setattr(CODER, "chat_turn", fake_chat_turn)
    tok = login(client)
    db = client.app.state.database.SessionLocal()
    S.set_value(db, "coder_model", "saved-model")
    db.commit()
    db.close()
    r = post_json(client, "/coder/chat", tok, {"message": "is bug ko theek karo", "history": [{"role": "user", "text": "hi"}], "open_file": "pkgfile.py"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["reply"] == "done"
    assert captured["model"] == "saved-model"
    assert "pkgfile.py" in captured["message"]
    assert "is bug ko theek karo" in captured["message"]
    assert captured["history"] == [{"role": "user", "text": "hi"}]
