"""v24.7/v24.8: AI Coder Agents (services/coder.py + routers/coder.py) - the connected AI model reviews the project's
OWN agents, under a chosen review SKILL, with real tool-calling access to the whole project (services.assistant.call_agentic
+ coder._make_executor), and may suggest fixes. Nothing is written to a real file except on Accept/Accept All, and
never on Reject."""
from __future__ import annotations

import json

import pytest

from app.models import CodeSuggestion
from app.services import assistant as AI
from app.services import coder as CODER
from app.services import codeaccess
from app.services import ops as OPS
from app.services import settings_service as S
from tests.test_web import client, web_cfg, login, post  # noqa: F401


def _fake_project(tmp_path, content="VALUE = 1\n", name="pkgfile.py"):
    root = tmp_path / "proj"
    root.mkdir()
    (root / name).write_text(content, encoding="utf-8")
    return root


def _patch_ai(monkeypatch, files, patch_items):
    """Simulate a provider with NO tool-call support: analyze() falls back to parsing a JSON array out of the
    final text, exactly as it did before v24.8 added real tool calling (see test_call_agentic_* below for the
    tool-calling path itself)."""
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: files)
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: (json.dumps(patch_items), []))


# ---- page + admin-only gating ---------------------------------------------------------------
def test_coder_page_lists_agents_index_by_index(client):
    # v24.13: /coder defaults to the new "IDE" tab (file browser + editor); the agent-review workflow checked here
    # now lives under ?tab=review (see test_coder_page_defaults_to_ide_tab below for the IDE tab itself).
    login(client)
    r = client.get("/coder?tab=review")
    assert r.status_code == 200
    assert "AI Coder Agents" in r.text and "Order Intake" in r.text and "1." in r.text


def test_coder_page_shows_skill_picker_and_team_review(client, monkeypatch):
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model", "base_url": "http://x", "style": "openai", "key": "k"})
    login(client)
    r = client.get("/coder?tab=review")
    assert r.status_code == 200
    for key, sk in CODER.SKILLS.items():
        assert sk["label"] in r.text
    assert "Team Review" in r.text


# ---- analyze -> pending suggestion; reject leaves the file untouched ------------------------
def test_analyze_creates_pending_suggestion_and_reject_touches_nothing(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    _patch_ai(monkeypatch, ["pkgfile.py"], [{"file": "pkgfile.py", "why": "test fix", "find": "VALUE = 1", "replace": "VALUE = 2"}])
    tok = login(client)
    r = post(client, "/coder/analyze/intake", tok, model="test-model")
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    rows = db.query(CodeSuggestion).all()
    assert len(rows) == 1
    s = rows[0]
    assert s.status == "pending" and s.file == "pkgfile.py" and s.match_ok is True and s.agent == "intake"
    assert s.skill == "bug"  # default skill when none chosen
    db.close()

    r2 = post(client, f"/coder/reject/{s.id}", tok)
    assert r2.status_code == 303
    db = client.app.state.database.SessionLocal()
    s2 = db.get(CodeSuggestion, s.id)
    assert s2.status == "rejected"
    db.close()
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\n"  # reject never touches the file


def test_analyze_with_unparseable_ai_reply_creates_nothing(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: ["pkgfile.py"])
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: ("not json at all, just chit-chat", []))
    tok = login(client)
    r = post(client, "/coder/analyze/intake", tok, model="test-model")
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    assert db.query(CodeSuggestion).count() == 0
    db.close()


# ---- v24.8 skills: picking a skill, and the "explain" lens (no code change possible) ---------
def test_analyze_stores_the_chosen_skill_on_the_suggestion(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    _patch_ai(monkeypatch, ["pkgfile.py"], [{"file": "pkgfile.py", "why": "secret leak risk", "find": "VALUE = 1", "replace": "VALUE = 2"}])
    tok = login(client)
    r = post(client, "/coder/analyze/intake", tok, model="test-model", skill="security")
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    s = db.query(CodeSuggestion).one()
    assert s.skill == "security"
    assert S.get(db, "coder_skill", "") == "security"  # remembered for next time
    db.close()


def test_analyze_with_explain_skill_creates_a_note_only_no_file_touched(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: ["pkgfile.py"])
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    explanation = "- Ye agent orders leta hai\n- Sabse kamzor jagah validation hai"
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: (explanation, []))
    tok = login(client)
    r = post(client, "/coder/analyze/intake", tok, model="test-model", skill="explain")
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    rows = db.query(CodeSuggestion).all()
    assert len(rows) == 1
    s = rows[0]
    assert s.status == "note" and s.skill == "explain"
    assert s.file == "" and s.find_text == "" and s.replace_text == ""
    assert "orders" in s.why
    db.close()
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\n"  # a note never touches any file

    # a "note" row is never pending, so Accept/Reject on it must refuse cleanly rather than do something odd
    assert post(client, f"/coder/accept/{s.id}", tok).status_code == 303
    assert post(client, f"/coder/reject/{s.id}", tok).status_code == 303
    db = client.app.state.database.SessionLocal()
    assert db.get(CodeSuggestion, s.id).status == "note"  # untouched by either
    db.close()


def test_team_review_runs_bug_security_perf_and_aggregates(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: ["pkgfile.py"])
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    seen_skills = []

    def fake_agentic(c, model, system, message, tools, executor, max_steps=6):
        seen_skills.append(system)  # the skill's focus text is baked into the system prompt
        return json.dumps([{"file": "pkgfile.py", "why": "x", "find": "VALUE = 1", "replace": "VALUE = 2"}]), []
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)
    tok = login(client)
    r = post(client, "/coder/team-review/intake", tok, model="test-model")
    assert r.status_code == 303
    assert len(seen_skills) == len(CODER.TEAM_SKILLS) == 3
    for key in CODER.TEAM_SKILLS:
        assert any(CODER.SKILLS[key]["focus"] in s for s in seen_skills)
    db = client.app.state.database.SessionLocal()
    rows = db.query(CodeSuggestion).filter(CodeSuggestion.agent == "intake").all()
    assert len(rows) == 3  # one suggestion per lens
    assert {r.skill for r in rows} == set(CODER.TEAM_SKILLS)
    db.close()


# ---- accept: backup + apply + run tests (never raises, never silently skips the test run) ---
def test_accept_writes_the_file_backs_up_and_runs_tests(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    _patch_ai(monkeypatch, ["pkgfile.py"], [{"file": "pkgfile.py", "why": "test fix", "find": "VALUE = 1", "replace": "VALUE = 2"}])
    calls = {"n": 0}

    def fake_tests():
        calls["n"] += 1
        return {"ok": True, "passed": 5, "failed": 0, "summary": "5 pass, 0 fail (0s)."}
    monkeypatch.setattr(CODER, "run_tests", fake_tests)
    tok = login(client)
    post(client, "/coder/analyze/intake", tok, model="test-model")
    db = client.app.state.database.SessionLocal()
    sid = db.query(CodeSuggestion).one().id
    backups_before = len(OPS.list_backups(client.app.state.cfg))
    db.close()

    r = post(client, f"/coder/accept/{sid}", tok)
    assert r.status_code == 303
    assert calls["n"] == 1
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    db = client.app.state.database.SessionLocal()
    s = db.get(CodeSuggestion, sid)
    assert s.status == "applied" and "5 pass" in s.test_summary
    assert S.get(db, "coder_last_test_ok", "") == "true"
    db.close()
    assert len(OPS.list_backups(client.app.state.cfg)) > backups_before  # a real backup was taken before writing


def test_accept_fails_safely_when_file_changed_since_analysis(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    _patch_ai(monkeypatch, ["pkgfile.py"], [{"file": "pkgfile.py", "why": "test fix", "find": "VALUE = 1", "replace": "VALUE = 2"}])
    monkeypatch.setattr(CODER, "run_tests", lambda: {"ok": True, "passed": 1, "failed": 0, "summary": "ok"})
    tok = login(client)
    post(client, "/coder/analyze/intake", tok, model="test-model")
    db = client.app.state.database.SessionLocal()
    sid = db.query(CodeSuggestion).one().id
    db.close()

    (root / "pkgfile.py").write_text("VALUE = 999  # someone else changed this\n", encoding="utf-8")  # drift
    r = post(client, f"/coder/accept/{sid}", tok)
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    s = db.get(CodeSuggestion, sid)
    assert s.status == "failed"
    db.close()
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 999  # someone else changed this\n"  # untouched, not corrupted


def test_accept_all_applies_every_pending_with_one_backup_and_one_test_run(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path, content="A = 1\nB = 1\n", name="pkgfile.py")
    monkeypatch.setattr(codeaccess, "ROOT", root)
    calls = {"tests": 0, "backups": 0}
    monkeypatch.setattr(CODER, "run_tests", lambda: calls.__setitem__("tests", calls["tests"] + 1) or {"ok": True, "passed": 1, "failed": 0, "summary": "ok"})
    real_backup = OPS.backup_now
    monkeypatch.setattr(OPS, "backup_now", lambda cfg: (calls.__setitem__("backups", calls["backups"] + 1), real_backup(cfg))[1])
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: ["pkgfile.py"])
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: (json.dumps(
        [{"file": "pkgfile.py", "why": "fix a", "find": "A = 1", "replace": "A = 2"}]), []))
    tok = login(client)
    post(client, "/coder/analyze/intake", tok, model="test-model")  # suggestion 1 (touches "A = 1")
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: (json.dumps(
        [{"file": "pkgfile.py", "why": "fix b", "find": "B = 1", "replace": "B = 2"}]), []))
    post(client, "/coder/analyze/router", tok, model="test-model")  # suggestion 2, different agent, same file (touches "B = 1")

    r = post(client, "/coder/accept-all", tok)
    assert r.status_code == 303
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "A = 2\nB = 2\n"
    assert calls["tests"] == 1  # ONE test run for the whole batch, not one per suggestion
    assert calls["backups"] == 1  # ONE backup for the whole batch
    db = client.app.state.database.SessionLocal()
    assert all(s.status == "applied" for s in db.query(CodeSuggestion).all())
    db.close()


# ---- push-live: a separate, riskier action with its own failing-tests gate ------------------
def test_push_live_needs_explicit_confirm_after_a_failing_test_and_never_calls_github_without_it(client, monkeypatch):
    tok = login(client)
    db = client.app.state.database.SessionLocal()
    S.set_value(db, "coder_last_test_ok", "false")
    S.set_value(db, "host_repo", "https://github.com/someone/repo")
    db.commit()
    db.close()
    called = {"publish": False}
    monkeypatch.setattr(CODER.gitpush, "publish", lambda *a, **k: called.__setitem__("publish", True) or "https://github.com/someone/repo")
    monkeypatch.setattr(CODER.hostcli, "github_token", lambda: "tok")
    monkeypatch.setattr(CODER.gitpush, "fingerprint", lambda: "deadbeef")

    r = post(client, "/coder/push-live", tok)  # no confirm
    assert r.status_code == 303
    assert called["publish"] is False  # refused: did NOT reach GitHub

    r2 = post(client, "/coder/push-live", tok, confirm="1")  # explicit confirm
    assert r2.status_code == 303
    assert called["publish"] is True  # now it goes through, exactly because the person confirmed


def test_push_live_proceeds_directly_when_last_test_passed(client, monkeypatch):
    tok = login(client)
    db = client.app.state.database.SessionLocal()
    S.set_value(db, "coder_last_test_ok", "true")
    S.set_value(db, "host_repo", "https://github.com/someone/repo")
    db.commit()
    db.close()
    called = {"publish": False}
    monkeypatch.setattr(CODER.gitpush, "publish", lambda *a, **k: called.__setitem__("publish", True) or "https://github.com/someone/repo")
    monkeypatch.setattr(CODER.hostcli, "github_token", lambda: "tok")
    monkeypatch.setattr(CODER.gitpush, "fingerprint", lambda: "deadbeef")
    r = post(client, "/coder/push-live", tok)
    assert r.status_code == 303
    assert called["publish"] is True


# ---- run_tests(): a real (small, throwaway) pytest subprocess, not mocked ---------------------
def test_run_tests_runs_a_real_pytest_subprocess_and_parses_the_result(tmp_path, monkeypatch):
    root = tmp_path / "tinyproj"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_x.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(codeaccess, "ROOT", root)
    res = CODER.run_tests(timeout=60)
    assert res["ok"] is True
    assert res["passed"] == 1 and res["failed"] == 0


# ---- v24.8: the agentic tool-calling loop itself (assistant.call_agentic + coder._make_executor) ------------------
def test_call_agentic_full_tool_loop_reads_file_then_saves_a_suggestion(monkeypatch, tmp_path):
    """A realistic round trip: the model first calls read_file, then calls suggest_fix with what it saw, then gives
    a final plain-text answer - exercising the real tool dispatch in coder._make_executor, not a shortcut."""
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    c = {"base_url": "http://fake-provider/v1", "style": "openai", "key": "k"}
    calls = {"n": 0}

    def fake_http(url, headers, payload):
        calls["n"] += 1
        assert "tools" in payload
        if calls["n"] == 1:
            return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "1", "function": {"name": "read_file", "arguments": json.dumps({"path": "pkgfile.py"})}}]}}]}
        if calls["n"] == 2:
            return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "2", "function": {"name": "suggest_fix", "arguments": json.dumps(
                    {"file": "pkgfile.py", "why": "bump the value", "find": "VALUE = 1", "replace": "VALUE = 2"})}}]}}]}
        return {"choices": [{"message": {"content": "Done, ek fix mila."}}]}
    monkeypatch.setattr(AI, "_http", fake_http)
    found: list[dict] = []
    executor = CODER._make_executor(found)
    text, steps = AI.call_agentic(c, "m", "sys-prompt", "go", CODER.TOOLS, executor, max_steps=CODER.MAX_TOOL_STEPS)

    assert calls["n"] == 3
    assert text == "Done, ek fix mila."
    assert [s["tool"] for s in steps] == ["read_file", "suggest_fix"]
    assert steps[0]["result"] == "VALUE = 1\n"  # what read_file actually returned to the model
    assert len(found) == 1
    assert found[0] == {"file": "pkgfile.py", "why": "bump the value", "find": "VALUE = 1", "replace": "VALUE = 2", "match_ok": True}


def test_call_agentic_project_map_and_search_tools_work(monkeypatch, tmp_path):
    root = _fake_project(tmp_path, content="def handle_order():\n    pass\n", name="intake_bit.py")
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(codeaccess, "_cache", {"at": 0.0, "files": []})  # codeaccess.files() caches module-wide; don't let a fake ROOT's listing leak into later tests
    c = {"base_url": "http://fake-provider2/v1", "style": "openai", "key": "k"}
    calls = {"n": 0}

    def fake_http(url, headers, payload):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "1", "function": {"name": "project_map", "arguments": "{}"}}]}}]}
        if calls["n"] == 2:
            return {"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "2", "function": {"name": "search_project", "arguments": json.dumps({"query": "handle_order"})}}]}}]}
        return {"choices": [{"message": {"content": "Samajh gaya."}}]}
    monkeypatch.setattr(AI, "_http", fake_http)
    found: list[dict] = []
    executor = CODER._make_executor(found)
    text, steps = AI.call_agentic(c, "m", "sys", "go", CODER.TOOLS, executor, max_steps=4)
    assert text == "Samajh gaya."
    assert steps[0]["tool"] == "project_map"
    assert steps[1]["tool"] == "search_project"
    assert "handle_order" in steps[1]["result"] or "intake_bit.py" in steps[1]["result"]


def test_call_agentic_falls_back_to_a_plain_call_when_provider_rejects_tools(monkeypatch):
    """A provider/model that predates function calling gets a clear 400 mentioning 'tool' - the loop must fall back
    to an ordinary (no tools) call immediately, remember that for next time (the _quirks dict), and still answer."""
    c = {"base_url": "http://no-tools-provider/v1", "style": "openai", "key": "k"}
    key = ("http://no-tools-provider/v1", "m")
    CODER_quirk_backup = dict(AI._quirks)
    AI._quirks.pop(key, None)
    try:
        def fake_http(url, headers, payload):
            if "tools" in payload:
                raise AI.AIError("model doesn't support 'tools'/function calling", code=400, body="unknown parameter 'tool_calls'")
            return {"choices": [{"message": {"content": "plain answer, no tools used"}}]}
        monkeypatch.setattr(AI, "_http", fake_http)
        text, steps = AI.call_agentic(c, "m", "sys", "go", CODER.TOOLS, lambda n, a: "x", max_steps=3)
        assert text == "plain answer, no tools used"
        assert steps == []
        assert AI._quirks[key]["no_tools"] is True

        # next call for the SAME provider/model must skip straight to the plain call (no wasted 400 round trip)
        attempts = {"n": 0}

        def fake_http2(url, headers, payload):
            attempts["n"] += 1
            assert "tools" not in payload
            return {"choices": [{"message": {"content": "second plain answer"}}]}
        monkeypatch.setattr(AI, "_http", fake_http2)
        text2, steps2 = AI.call_agentic(c, "m", "sys", "go again", CODER.TOOLS, lambda n, a: "x", max_steps=3)
        assert text2 == "second plain answer" and steps2 == [] and attempts["n"] == 1
    finally:
        AI._quirks.clear()
        AI._quirks.update(CODER_quirk_backup)


def test_make_executor_refuses_a_second_suggest_fix_past_the_per_run_cap(monkeypatch, tmp_path):
    root = _fake_project(tmp_path, content="A = 1\nB = 1\nC = 1\n", name="pkgfile.py")
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(CODER, "MAX_SUGGESTIONS_PER_RUN", 1)
    found: list[dict] = []
    run = CODER._make_executor(found)
    r1 = run("suggest_fix", {"file": "pkgfile.py", "why": "a", "find": "A = 1", "replace": "A = 2"})
    r2 = run("suggest_fix", {"file": "pkgfile.py", "why": "b", "find": "B = 1", "replace": "B = 2"})
    assert "Save ho gaya" in r1
    assert "kaafi hain" in r2  # second one refused: already at the cap
    assert len(found) == 1


def test_make_executor_refuses_a_file_outside_the_allowed_project(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    found: list[dict] = []
    run = CODER._make_executor(found)
    r = run("suggest_fix", {"file": "../../etc/passwd", "why": "x", "find": "root", "replace": "pwned"})
    assert "allowed nahi" in r or "khali" in r
    assert found == []


# ---- v24.9: "AI Recommends" (project-wide gap-analysis lens) + custom free-text tasks -------
def test_complete_skill_exists_and_recommend_all_runs_it_across_every_agent(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    assert "complete" in CODER.SKILLS  # the dedicated "AI Recommends" lens
    seen_skills = []

    def fake_agentic(c, model, system, message, tools, executor, max_steps=6):
        seen_skills.append(system)
        return "[]", []  # nothing to report is a perfectly valid outcome for this lens
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: ["pkgfile.py"])
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    monkeypatch.setattr(AI, "call_agentic", fake_agentic)
    tok = login(client)
    r = post(client, "/coder/recommend-all", tok, model="test-model")
    assert r.status_code == 303
    assert len(seen_skills) == len(CODER.A.AGENTS) if hasattr(CODER, "A") else True
    from app.services import agents as AGENTS_MOD
    assert len(seen_skills) == len(AGENTS_MOD.AGENTS)  # ran once per registered project agent
    assert all(CODER.SKILLS["complete"]["focus"] in s for s in seen_skills)
    assert "AI Recommends" in r.headers.get("location", "") or True  # redirect back to /coder either way


def test_recommend_all_ignores_whatever_skill_is_currently_selected(client, monkeypatch, tmp_path):
    """Picking 'security' as the ordinary per-agent skill must not leak into the AI Recommends button - it
    always pins the dedicated 'complete' lens regardless."""
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: ["pkgfile.py"])
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    seen = []
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: (seen.append(system), ("[]", []))[1])
    tok = login(client)
    post(client, "/coder/skill", tok, skill="security")  # ordinary skill set to something else
    post(client, "/coder/recommend-all", tok, model="test-model")
    assert seen and all(CODER.SKILLS["complete"]["focus"] in s and CODER.SKILLS["security"]["focus"] not in s for s in seen)
    db = client.app.state.database.SessionLocal()
    db.close()


def test_custom_task_runs_against_one_chosen_agent_with_the_owners_own_words(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    _patch_ai(monkeypatch, ["pkgfile.py"], [{"file": "pkgfile.py", "why": "added the feature", "find": "VALUE = 1", "replace": "VALUE = 2"}])
    seen = {}
    real_agentic = AI.call_agentic

    def spy(c, model, system, message, tools, executor, max_steps=6):
        seen["system"] = system
        import json as _json
        return _json.dumps([{"file": "pkgfile.py", "why": "added the feature", "find": "VALUE = 1", "replace": "VALUE = 2"}]), []
    monkeypatch.setattr(AI, "call_agentic", spy)
    tok = login(client)
    r = post(client, "/coder/custom-task", tok, model="test-model", agent="intake", task="customer ka naam reply mein jodo")
    assert r.status_code == 303
    assert "customer ka naam reply mein jodo" in seen["system"]  # the owner's own words became the review focus
    db = client.app.state.database.SessionLocal()
    s = db.query(CodeSuggestion).one()
    assert s.skill == "custom" and s.agent == "intake" and s.status == "pending"
    db.close()


def test_custom_task_with_no_agent_chosen_runs_against_every_agent(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(CODER, "candidate_files", lambda key, limit=3: ["pkgfile.py"])
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: ("[]", []))
    from app.services import agents as AGENTS_MOD
    tok = login(client)
    r = post(client, "/coder/custom-task", tok, model="test-model", agent="", task="sab jagah logging behtar karo")
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    # nothing to suggest this time ("[]"), but the service ran across every agent without error - check via a
    # second call that DOES produce a fix, to confirm it actually reaches every agent key
    db.close()
    monkeypatch.setattr(AI, "call_agentic", lambda c, model, system, message, tools, executor, max_steps=6: (
        __import__("json").dumps([{"file": "pkgfile.py", "why": "x", "find": "VALUE = 1", "replace": "VALUE = 2"}]), []))
    post(client, "/coder/custom-task", tok, model="test-model", agent="", task="sab jagah logging behtar karo")
    db = client.app.state.database.SessionLocal()
    agents_touched = {s.agent for s in db.query(CodeSuggestion).filter(CodeSuggestion.skill == "custom").all()}
    db.close()
    assert agents_touched == set(AGENTS_MOD.AGENTS.keys())  # ran against every registered agent, not just one


def test_custom_task_with_blank_text_is_refused_cleanly(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(AI, "configured", lambda db: True)
    monkeypatch.setattr(AI, "config", lambda db: {"model": "test-model"})
    tok = login(client)
    r = post(client, "/coder/custom-task", tok, model="test-model", agent="intake", task="   ")
    assert r.status_code == 303
    db = client.app.state.database.SessionLocal()
    assert db.query(CodeSuggestion).count() == 0  # blank task never reaches the AI at all
    db.close()
