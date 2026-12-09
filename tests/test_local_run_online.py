"""v24.46: the start file decides by itself whether anything must run on this PC."""
import importlib.util
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _lr():
    spec = importlib.util.spec_from_file_location("local_run_t", ROOT / "scripts" / "local_run.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _db(tmp_path, **kv):
    p = tmp_path / "a.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    con.executemany("INSERT INTO settings VALUES (?,?)", list(kv.items()))
    con.commit()
    con.close()
    return {"DATABASE_URL": f"sqlite:///{p}"}


def test_hosted_project_starts_online_only(tmp_path, monkeypatch):
    monkeypatch.delenv("CHEAPEDEAL_LOCAL", raising=False)
    lr = _lr()
    env = _db(tmp_path, host_repo="https://github.com/v/r", host_render_url="https://x.onrender.com")
    assert lr.online_mode(env, set()) is True
    assert lr.online_mode(env, {"--local"}) is False  # escape hatch
    monkeypatch.setenv("CHEAPEDEAL_LOCAL", "1")
    assert lr.online_mode(env, set()) is False


def test_not_hosted_yet_or_switched_off_keeps_the_local_app(tmp_path, monkeypatch):
    monkeypatch.delenv("CHEAPEDEAL_LOCAL", raising=False)
    lr = _lr()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert lr.online_mode(_db(tmp_path / "a"), set()) is False  # first time: the local app is needed for the first Start
    assert lr.online_mode({"DATABASE_URL": "sqlite:///" + str(tmp_path / "none.db")}, set()) is False
    env = _db(tmp_path / "b", host_repo="r", host_render_url="u", online_only="false")
    assert lr.online_mode(env, set()) is False
