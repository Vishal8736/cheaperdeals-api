"""v24.40: AI Coder Agents workbench - overview numbers, readable diff, undo, bulk accept/reject, export, and the new IDE status bar / palette markup."""
from __future__ import annotations

from app.models import CodeSuggestion
from app.services import coder as CODER
from app.services import codeaccess
from tests.test_web import client, web_cfg, login, post  # noqa: F401


def _seed(client, tmp_path, monkeypatch, n=1):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pkgfile.py").write_text("VALUE = 1\nOTHER = 5\n", encoding="utf-8")
    monkeypatch.setattr(codeaccess, "ROOT", root)
    calls = {"n": 0}

    def fake_tests():
        calls["n"] += 1
        return {"ok": True, "passed": 1, "failed": 0, "summary": "1 pass, 0 fail"}
    monkeypatch.setattr(CODER, "run_tests", fake_tests)
    ids = []
    with client.app.state.database.SessionLocal() as db:
        items = [("VALUE = 1", "VALUE = 2"), ("OTHER = 5", "OTHER = 6"), ("NOPE = 0", "NOPE = 1")][:max(n, 1)]
        for find, rep in items:
            s = CodeSuggestion(agent="intake", skill="bug", model="m", file="pkgfile.py", why="fix it", find_text=find, replace_text=rep, match_ok=True)
            db.add(s)
            db.flush()
            ids.append(s.id)
        db.commit()
    return root, ids, calls


def test_diff_lines_marks_added_and_removed():
    d = CODER.diff_lines("a = 1\nb = 2", "a = 1\nb = 3\nc = 4")
    kinds = [k for k, _ in d]
    assert "-" in kinds and kinds.count("+") == 2 and ("-", "b = 2") in d and ("+", "b = 3") in d and ("+", "c = 4") in d


def test_stats_counts_statuses_and_accept_rate(client):
    with client.app.state.database.SessionLocal() as db:
        for st in ("pending", "applied", "applied", "rejected"):
            db.add(CodeSuggestion(agent="intake", skill="bug", file="f.py", status=st))
        db.commit()
        st = CODER.stats(db)
    assert st["total"] == 4 and st["by_status"]["applied"] == 2 and st["pending_by_agent"] == {"intake": 1}
    assert st["accept_rate"] == 67  # 2 applied of 3 decided


def test_undo_puts_the_old_code_back_and_is_marked(client, tmp_path, monkeypatch):
    root, ids, calls = _seed(client, tmp_path, monkeypatch)
    tok = login(client)
    post(client, f"/coder/accept/{ids[0]}", tok)
    assert "VALUE = 2" in (root / "pkgfile.py").read_text(encoding="utf-8")
    r = post(client, f"/coder/undo/{ids[0]}", tok)
    assert r.status_code == 303
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\nOTHER = 5\n"
    with client.app.state.database.SessionLocal() as db:
        s = db.get(CodeSuggestion, ids[0])
        assert s.status == "undone" and "Wapas kar diya" in s.result
    assert calls["n"] == 2  # tests ran after accept and after undo


def test_undo_refuses_when_file_changed_pending_or_nothing_to_restore(client, tmp_path, monkeypatch):
    root, ids, _ = _seed(client, tmp_path, monkeypatch)
    with client.app.state.database.SessionLocal() as db:
        assert "applied" in CODER.undo(db, client.app.state.cfg, ids[0])["error"]  # still pending
    tok = login(client)
    post(client, f"/coder/accept/{ids[0]}", tok)
    (root / "pkgfile.py").write_text("SOMETHING ELSE\n", encoding="utf-8")  # drift
    with client.app.state.database.SessionLocal() as db:
        res = CODER.undo(db, client.app.state.cfg, ids[0])
        assert not res["ok"] and "badal chuki" in res["error"] and db.get(CodeSuggestion, ids[0]).status == "applied"
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "SOMETHING ELSE\n"  # untouched
    with client.app.state.database.SessionLocal() as db:
        s = CodeSuggestion(agent="intake", skill="bug", file="pkgfile.py", find_text="x", replace_text="", status="applied")
        db.add(s)
        db.commit()
        assert "wapas rakhne" in CODER.undo(db, client.app.state.cfg, s.id)["error"]


def test_bulk_accept_applies_only_the_chosen_ones_with_one_test_run(client, tmp_path, monkeypatch):
    root, ids, calls = _seed(client, tmp_path, monkeypatch, n=3)
    tok = login(client)
    r = client.post("/coder/bulk", data={"csrf_token": tok, "action": "accept", "ids": [str(ids[0]), str(ids[2])]})
    assert r.status_code == 303
    text = (root / "pkgfile.py").read_text(encoding="utf-8")
    assert "VALUE = 2" in text and "OTHER = 5" in text  # the middle one was not chosen
    assert calls["n"] == 1
    with client.app.state.database.SessionLocal() as db:
        assert [db.get(CodeSuggestion, i).status for i in ids] == ["applied", "pending", "failed"]  # third cannot match -> fails safely


def test_bulk_reject_touches_no_file_and_empty_choice_is_an_error(client, tmp_path, monkeypatch):
    root, ids, calls = _seed(client, tmp_path, monkeypatch, n=2)
    tok = login(client)
    client.post("/coder/bulk", data={"csrf_token": tok, "action": "reject", "ids": [str(ids[0]), str(ids[1])]})
    assert (root / "pkgfile.py").read_text(encoding="utf-8") == "VALUE = 1\nOTHER = 5\n" and calls["n"] == 0
    with client.app.state.database.SessionLocal() as db:
        assert {db.get(CodeSuggestion, i).status for i in ids} == {"rejected"}
        assert not CODER.bulk(db, client.app.state.cfg, [], "accept")["ok"]


def test_export_markdown_has_diff_and_honours_status_filter(client, tmp_path, monkeypatch):
    _seed(client, tmp_path, monkeypatch, n=2)
    tok = login(client)
    r = client.get("/coder/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and "```diff" in r.text and "-VALUE = 1" in r.text and "+VALUE = 2" in r.text
    assert "## #" not in client.get("/coder/export?status=applied").text


def test_review_tab_shows_overview_filters_diff_bulk_and_undo(client, tmp_path, monkeypatch):
    _, ids, _ = _seed(client, tmp_path, monkeypatch, n=2)
    tok = login(client)
    post(client, f"/coder/accept/{ids[0]}", tok)
    t = client.get("/coder?tab=review").text
    for needle in ("cdr-cards", "Faisla baaki", "Accept rate", 'id="cdr-chips"', 'id="bulk-form"', "cdr-pick", "cdr-l-add", "cdr-l-del", "Undo (wapas karo)", "/coder/export", "Diff copy karo"):
        assert needle in t, needle
    assert "<script>alert" not in t


def test_diff_is_escaped_not_injected(client):
    with client.app.state.database.SessionLocal() as db:
        db.add(CodeSuggestion(agent="intake", skill="bug", file="f.py", find_text="x = 1", replace_text="x = '<script>alert(1)</script>'", match_ok=True))
        db.commit()
    login(client)
    t = client.get("/coder?tab=review").text
    assert "<script>alert(1)</script>" not in t and "&lt;script&gt;alert(1)" in t


def test_ide_tab_has_status_bar_palette_and_shortcuts(client):
    login(client)
    t = client.get("/coder").text
    for needle in ('id="ide-status"', 'id="st-pos"', 'id="pal-back"', 'id="pal-in"', 'id="keys-back"', "Ctrl+K", "Line par jao"):
        assert needle in t, needle


def test_empty_message_only_when_there_really_are_no_suggestions(client, tmp_path, monkeypatch):
    login(client)
    assert "Abhi koi sujhaav nahi" in client.get("/coder?tab=review").text
    _seed(client, tmp_path, monkeypatch)
    assert "Abhi koi sujhaav nahi" not in client.get("/coder?tab=review").text
