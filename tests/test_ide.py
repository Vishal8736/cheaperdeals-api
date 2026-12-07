"""v24.13: the "IDE" tab on /coder - a real file tree + syntax-highlighted editor over the whole project, so the
owner can browse and hand-edit any allowed file himself. services/ide.py is a COMPLETELY SEPARATE write path from
the AI's own read-only view (codeaccess.py) and its narrow find/replace Accept pipeline (services/coder.py) - see
that module's own docstring for why. These tests cover: the file tree, raw (unredacted) read/write/create/delete
with their safety checks, the pre-save snapshot, the new router endpoints, and that the AI-review workflow (now on
?tab=review) still works exactly as before once it is no longer the page's default view."""
from __future__ import annotations

import json
import subprocess
import sys

from app.models import CodeSuggestion
from app.services import codeaccess
from app.services import coder as CODER
from app.services import ide as IDE
from app.services import settings_service as S
from tests.test_web import client, web_cfg, login  # noqa: F401


def _fake_project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pkgfile.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "notes.md").write_text("# hello\n", encoding="utf-8")
    (root / "secrets.env").write_text("SECRET=xyz\n", encoding="utf-8")  # must stay unreachable
    sub = root / "sub"
    sub.mkdir()
    (sub / "inner.py").write_text("X = 2\n", encoding="utf-8")
    return root


def post_json(c, url, tok, body):
    return c.post(url, json=body, headers={"X-CSRF-Token": tok})


# ---- tree() -----------------------------------------------------------------------------------
def test_tree_builds_nested_structure_folders_before_files(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    t = IDE.tree()
    names = [c["name"] for c in t["children"]]
    assert "sub" in names and "pkgfile.py" in names and "notes.md" in names
    assert "secrets.env" not in names  # codeaccess.allowed() already excludes it
    # folders sort before files
    assert t["children"][0]["type"] == "dir"
    sub_node = next(c for c in t["children"] if c["name"] == "sub")
    assert sub_node["children"][0]["path"] == "sub/inner.py"


# ---- read() -------------------------------------------------------------------------------
def test_read_returns_raw_unredacted_content(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, content = IDE.read("pkgfile.py")
    assert ok and content == "VALUE = 1\n"


def test_read_rejects_disallowed_missing_and_escaping_paths(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.read("secrets.env")
    assert not ok
    ok, msg = IDE.read("does_not_exist.py")
    assert not ok
    ok, msg = IDE.read("../outside.py")
    assert not ok


# ---- write() + snapshot --------------------------------------------------------------------
def test_write_saves_new_content_and_snapshots_the_old_version(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.write("pkgfile.py", "VALUE = 99\n")
    assert ok
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 99\n"
    backups = list((root / "data" / "code_edits_backup").glob("pkgfile.py.*.bak"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "VALUE = 1\n"  # the PRE-edit content, not the new one


def test_write_rejects_a_file_that_does_not_exist_yet(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.write("brand_new.py", "X = 1\n")
    assert not ok
    assert not (root / "brand_new.py").exists()


def test_write_rejects_disallowed_path_and_oversized_content(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.write("secrets.env", "SECRET=new\n")
    assert not ok
    ok, msg = IDE.write("pkgfile.py", "x" * (codeaccess.MAX_FILE + 1))
    assert not ok
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\n"  # untouched


def test_write_keeps_only_the_last_few_snapshots(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(IDE, "KEEP_SNAPSHOTS", 2)
    for i in range(4):
        IDE.write("pkgfile.py", f"VALUE = {i}\n")
    backups = list((root / "data" / "code_edits_backup").glob("pkgfile.py.*.bak"))
    assert len(backups) == 2


# ---- create() -------------------------------------------------------------------------------
def test_create_makes_a_brand_new_empty_file(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.create("fresh.py")
    assert ok
    assert (root / "fresh.py").read_text(encoding="utf-8") == ""
    assert "fresh.py" in codeaccess.files()  # cache was refreshed


def test_create_rejects_existing_file_missing_parent_and_bad_extension(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.create("pkgfile.py")
    assert not ok
    ok, msg = IDE.create("nosuchdir/fresh.py")
    assert not ok
    ok, msg = IDE.create("fresh.exe")
    assert not ok


# ---- delete() -------------------------------------------------------------------------------
def test_delete_removes_the_file_and_snapshots_it_first(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.delete("notes.md")
    assert ok
    assert not (root / "notes.md").exists()
    backups = list((root / "data" / "code_edits_backup").glob("notes.md.*.bak"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "# hello\n"
    assert "notes.md" not in codeaccess.files()


def test_delete_rejects_disallowed_or_missing_file(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    ok, msg = IDE.delete("secrets.env")
    assert not ok
    ok, msg = IDE.delete("nope.py")
    assert not ok


# ---- v24.19: run_command() - the Terminal panel's one real shell command ---------------------
def test_run_command_captures_stdout_and_exit_code(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    res = IDE.run_command(f"{json.dumps(sys.executable)} -c \"print(1+1)\"")
    assert res["ok"] is True and res["code"] == 0 and "2" in res["out"]


def test_run_command_captures_a_nonzero_exit_code_as_not_ok(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    res = IDE.run_command(f"{json.dumps(sys.executable)} -c \"import sys; sys.exit(3)\"")
    assert res["ok"] is False and res["code"] == 3


def test_run_command_rejects_an_empty_command_without_running_anything():
    res = IDE.run_command("   ")
    assert res["ok"] is False and res["code"] is None


def test_run_command_runs_inside_the_project_root(monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    res = IDE.run_command(f"{json.dumps(sys.executable)} -c \"import os; print(os.getcwd())\"")
    assert res["ok"] and str(root.resolve()) in res["out"]


def test_run_command_reports_a_clean_timeout_instead_of_hanging(monkeypatch):
    def fake_run(*a, **k):
        raise subprocess.TimeoutExpired(cmd="x", timeout=k.get("timeout", 1))
    monkeypatch.setattr(IDE.subprocess, "run", fake_run)
    res = IDE.run_command("anything", timeout=1)
    assert res["ok"] is False and res["timed_out"] is True


def test_run_command_truncates_a_very_long_output_from_the_end(monkeypatch):
    monkeypatch.setattr(IDE, "TERMINAL_MAX_OUTPUT", 100)

    class FakeProc:
        returncode = 0
        stdout = "x" * 500
        stderr = ""
    monkeypatch.setattr(IDE.subprocess, "run", lambda *a, **k: FakeProc())
    res = IDE.run_command("anything")
    assert len(res["out"]) < 500 and res["out"].endswith("x" * 100)


# ---- router: /coder/terminal ------------------------------------------------------------------
def test_coder_terminal_runs_a_command_through_the_live_route(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    tok = login(client)
    r = post_json(client, "/coder/terminal", tok, {"cmd": f"{json.dumps(sys.executable)} -c \"print(1+1)\""})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and "2" in body["out"]


def test_coder_terminal_requires_csrf(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    login(client)
    r = client.post("/coder/terminal", json={"cmd": "echo hi"})
    assert r.status_code == 403


# ---- router: /coder tabs ---------------------------------------------------------------------
def test_coder_page_defaults_to_ide_tab(client):
    login(client)
    r = client.get("/coder")
    assert r.status_code == 200
    assert "ide-tree" in r.text  # the IDE tab's file-tree container is on the default view
    assert "Order Intake" not in r.text  # the Review tab's agent list is NOT (lives on ?tab=review)
    r2 = client.get("/coder?tab=review")
    assert r2.status_code == 200 and "Order Intake" in r2.text and "ide-tree" not in r2.text


# ---- router: file read/save/new/delete/test-run -------------------------------------------
def test_coder_file_get_returns_raw_content_for_an_allowed_file(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    login(client)
    r = client.get("/coder/file", params={"path": "pkgfile.py"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and body["content"] == "VALUE = 1\n" and body["lang"] == "python"


def test_coder_file_get_404s_for_a_disallowed_path(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    login(client)
    r = client.get("/coder/file", params={"path": "secrets.env"})
    assert r.status_code == 404


def test_coder_file_save_writes_through_the_live_route(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    tok = login(client)
    r = post_json(client, "/coder/file/save", tok, {"path": "pkgfile.py", "content": "VALUE = 42\n"})
    assert r.status_code == 200 and r.json()["ok"]
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 42\n"


def test_coder_file_save_requires_csrf(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    login(client)
    r = client.post("/coder/file/save", json={"path": "pkgfile.py", "content": "VALUE = 7\n"})
    assert r.status_code == 403
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\n"  # untouched


def test_coder_file_new_and_delete_round_trip_through_live_routes(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    tok = login(client)
    r = post_json(client, "/coder/file/new", tok, {"path": "created.py"})
    assert r.status_code == 200 and r.json()["ok"]
    assert (root / "created.py").exists()
    r2 = post_json(client, "/coder/file/delete", tok, {"path": "created.py"})
    assert r2.status_code == 200 and r2.json()["ok"]
    assert not (root / "created.py").exists()


def test_coder_test_run_records_same_settings_keys_as_accept(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    monkeypatch.setattr(CODER, "run_tests", lambda timeout=CODER.TEST_TIMEOUT: {"ok": True, "summary": "3 passed"})
    tok = login(client)
    r = post_json(client, "/coder/test-run", tok, {})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and body["result"]["ok"] is True
    db = client.app.state.database.SessionLocal()
    assert S.get(db, "coder_last_test_ok", "") == "true"
    assert S.get(db, "coder_last_test_at", "") != ""
    db.close()


# ---- accept/reject: "next" decides which tab the redirect lands on --------------------------
def test_accept_next_param_sends_the_owner_back_to_whichever_tab_asked(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    tok = login(client)
    db = client.app.state.database.SessionLocal()
    s = CodeSuggestion(agent="intake", file="pkgfile.py", why="x", find_text="VALUE = 1", replace_text="VALUE = 2", match_ok=True)
    db.add(s)
    db.commit()
    sid = s.id
    db.close()
    r = client.post(f"/coder/accept/{sid}", data={"csrf_token": tok, "next": "/coder"})
    assert r.status_code == 303 and r.headers["location"] == "/coder"


def test_reject_defaults_to_the_review_tab_when_no_next_is_given(client, monkeypatch, tmp_path):
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    tok = login(client)
    db = client.app.state.database.SessionLocal()
    s = CodeSuggestion(agent="intake", file="pkgfile.py", why="x", find_text="VALUE = 1", replace_text="VALUE = 2", match_ok=True)
    db.add(s)
    db.commit()
    sid = s.id
    db.close()
    r = client.post(f"/coder/reject/{sid}", data={"csrf_token": tok})
    assert r.status_code == 303 and r.headers["location"] == "/coder?tab=review"


# ---- pending_by_file() ------------------------------------------------------------------------
def test_pending_by_file_groups_pending_suggestions_by_file_and_skips_note_rows(db):
    db.add(CodeSuggestion(agent="intake", file="a.py", why="fix a", find_text="f", replace_text="r", status="pending"))
    db.add(CodeSuggestion(agent="intake", file="a.py", why="fix a again", find_text="f2", replace_text="r2", status="pending"))
    db.add(CodeSuggestion(agent="intake", file="b.py", why="fix b", find_text="f", replace_text="r", status="pending"))
    db.add(CodeSuggestion(agent="intake", file="a.py", why="old, already applied", find_text="f3", replace_text="r3", status="applied"))
    db.add(CodeSuggestion(agent="intake", file="", why="just a note, no file", status="note"))
    db.commit()
    out = CODER.pending_by_file(db)
    assert set(out.keys()) == {"a.py", "b.py"}
    assert len(out["a.py"]) == 2 and len(out["b.py"]) == 1
    assert out["a.py"][0]["find"] == "f" and out["a.py"][0]["why"] == "fix a"


# ---- v24.15 bugfix: the `tojson` Jinja filter must not get double-escaped -----------------------
# Found by actually loading /coder in a real browser (not from reading the template): the IDE tab's whole inline
# <script> block - buildTree(), the editor, Save/Delete, the chat panel - has silently thrown a JS syntax error
# and done NOTHING since v24.13 shipped, in any real browser, despite every template-content test here passing.
# `tojson()` returned a plain str; Jinja2's autoescaping (on by default for .html templates) then ALSO HTML-entity-
# escaped that string on top of its own escaping, turning `{"name": "x"}` into `{&#34;name&#34;: &#34;x&#34;}` in
# the final page - valid inside an HTML ATTRIBUTE, but a browser does NOT decode HTML entities inside a literal
# <script> block's text, so that was invalid JavaScript ("Unexpected token '&'"), which silently aborted the
# entire script. No test here ever executed the page's JS in a browser, so nothing caught it.
def test_tojson_filter_round_trips_through_a_real_autoescaped_template_render(client):
    """Renders a real .html template (autoescape on, same as coder.html) through the actual app's Jinja env and
    its real `tojson` filter - not a reimplementation - embeds a value with a double-quote, an ampersand and a
    `<script>`-breaking substring (everything `tojson`'s own escaping exists to defang), and proves the result:
    (a) contains no HTML-entity sequences (the double-escaping bug's exact symptom), and (b) is valid, parseable
    JSON once tojson's own \\uXXXX escapes are reversed - i.e. a real <script> block executing this would not
    throw a syntax error."""
    env = client.app.state.templates.env
    tpl = env.from_string("<script>var X = {{ v|tojson }};</script>")
    value = {"name": 'quo"te', "amp": "a&b", "tag": "</script><b>"}
    rendered = tpl.render(v=value)
    for bad in ("&#34;", "&amp;", "&#39;", "&quot;", "&lt;", "&gt;"):
        assert bad not in rendered, f"double-escaped: found {bad!r} in {rendered!r}"
    raw = rendered[len("<script>var X = "):-len(";</script>")]
    unescaped = raw.replace("\\u003c", "<").replace("\\u003e", ">").replace("\\u0026", "&")
    assert json.loads(unescaped) == value


def test_coder_ide_tab_pending_json_has_no_html_entities_in_the_real_rendered_page(client, monkeypatch, tmp_path):
    """The same bug, proven end-to-end on the actual /coder page: a pending suggestion whose 'why' text contains
    a double-quote, an ampersand and a `</script>`-breaking substring (exactly what an AI-written explanation
    could contain) must still come out as clean, parseable JSON in `var IDE_PENDING = ...;` - not HTML-entity-
    mangled JS that would throw a syntax error and kill the tab's whole script, as it silently did before the
    `tojson` fix above."""
    root = _fake_project(tmp_path)
    monkeypatch.setattr(codeaccess, "ROOT", root)
    codeaccess.files(refresh=True)
    login(client)
    db = client.app.state.database.SessionLocal()
    db.add(CodeSuggestion(agent="intake", file="pkgfile.py", why='quo"te & a tag: </script><b>bad</b>',
                           find_text="VALUE = 1", replace_text="VALUE = 2", status="pending"))
    db.commit()
    db.close()
    r = client.get("/coder")
    assert r.status_code == 200
    html = r.text
    start = html.index("var IDE_PENDING = ") + len("var IDE_PENDING = ")
    end = html.index(";\n", start)
    raw = html[start:end]
    for bad in ("&#34;", "&amp;", "&#39;", "&quot;", "&lt;", "&gt;"):
        assert bad not in raw, f"double-escaped: found {bad!r} in {raw!r}"
    unescaped = raw.replace("\\u003c", "<").replace("\\u003e", ">").replace("\\u0026", "&")
    pending = json.loads(unescaped)  # a browser's JS parser would accept this too - that's the actual bug fixed
    assert pending["pkgfile.py"][0]["why"] == 'quo"te & a tag: </script><b>bad</b>'
    codeaccess.files(refresh=True)
