"""v24.75: the launcher waits for Render's new build before opening the private link; the sync-only local app does not reset POD."""
import importlib.util
import io
import json
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _lr():
    spec = importlib.util.spec_from_file_location("local_run_t", ROOT / "scripts" / "local_run.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _env(tmp_path):
    p = tmp_path / "t.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE settings (key TEXT, value TEXT)")
    con.execute("INSERT INTO settings VALUES ('host_render_url','https://x.onrender.com')")
    con.commit()
    con.close()
    return {"DATABASE_URL": f"sqlite:///{p}"}


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_waits_through_503_until_the_new_version_runs(tmp_path, monkeypatch):
    lr = _lr()
    want = lr.local_version()
    assert want
    seq = iter([urllib.error.HTTPError("u", 503, "x", {}, None), _Resp(json.dumps({"version": "0.0"}).encode()), _Resp(json.dumps({"version": want}).encode())])

    def fake(url, timeout=0):
        r = next(seq)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    monkeypatch.setattr(lr.time, "sleep", lambda s: None)
    said = []
    assert lr.wait_for_render(_env(tmp_path), said.append) is True
    assert any(want in x for x in said)


def test_gives_up_with_a_clear_message(tmp_path, monkeypatch):
    lr = _lr()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    t = iter(range(0, 100000, 30))
    monkeypatch.setattr(lr.time, "time", lambda: next(t))
    monkeypatch.setattr(lr.time, "sleep", lambda s: None)
    said = []
    assert lr.wait_for_render(_env(tmp_path), said.append, max_s=60) is False
    assert "minute" in said[-1]


def test_sync_only_app_skips_pod_reset():
    src = (ROOT / "api" / "app" / "main.py").read_text(encoding="utf-8")
    assert 'os.getenv("CHEAPEDEAL_ONLINE_FILE")' in src and src.index("CHEAPEDEAL_ONLINE_FILE") < src.index("reset_once")


def test_ipv4_args_resolves_and_skips_ip_literals(monkeypatch):
    import socket
    from app import db

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 1, 6, "", ("203.0.113.7", 0))])
    assert db.ipv4_args("postgresql+psycopg://u:p@ep-x.neon.tech/db") == {"hostaddr": "203.0.113.7"}
    assert db.ipv4_args("postgresql+psycopg://u:p@10.0.0.1/db") == {}
    monkeypatch.setenv("DB_FORCE_IPV4", "0")
    assert db.ipv4_args("postgresql+psycopg://u:p@ep-x.neon.tech/db") == {}
    monkeypatch.delenv("DB_FORCE_IPV4")

    def boom(*a, **k):
        raise socket.gaierror("no A record")
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    assert db.ipv4_args("postgresql+psycopg://u:p@ep-x.neon.tech/db") == {}


def test_db_copy_moves_rows_and_survives_dead_source(tmp_path):
    import importlib.util, os
    from app.db import Database
    from app import models  # noqa: F401
    from sqlalchemy import text

    spec = importlib.util.spec_from_file_location("db_copy", os.path.join(os.path.dirname(__file__), "..", "scripts", "db_copy.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    a, b = f"sqlite:///{tmp_path}/a.db", f"sqlite:///{tmp_path}/b.db"
    A = Database(a); A.create_all()
    tbl = next(t for t in __import__("app.db", fromlist=["Base"]).Base.metadata.sorted_tables if t.name == "settings")
    with A.engine.begin() as c:
        c.execute(tbl.insert().values(key="k1", value="v1"))
    r = m.copy(a, b, say=lambda *_: None)
    assert r["ok"] and r["copied"].get("settings") == 1
    with Database(b).engine.connect() as c:
        assert c.execute(text("select value from settings where key='k1'")).scalar() == "v1"
    assert m.copy(f"sqlite:////nonexistent_dir_x/a.db", f"sqlite:///{tmp_path}/c.db", say=lambda *_: None)["ok"] is False


def test_dead_server_still_gets_new_code_and_503_names_version(monkeypatch):
    from app.services import launch
    from app.version import VERSION
    import httpx

    class R:
        status_code = 503
        def json(self): return {"ok": False, "version": VERSION}
    class Cl:
        def get(self, *a, **k): return R()
    monkeypatch.setattr(launch.C, "client", lambda: Cl())
    assert launch.remote_version("https://x.onrender.com", tries=1) == VERSION


def test_set_database_builds_url_and_finds_region(monkeypatch):
    import importlib.util, os
    spec = importlib.util.spec_from_file_location("set_database", os.path.join(os.path.dirname(__file__), "..", "scripts", "set_database.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    u = m.build("abc", "p$$&&/x", "aws-0-ap-south-1.pooler.supabase.com")
    assert u == "postgresql://postgres.abc:p%24%24%26%26%2Fx@aws-0-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=require"
    monkeypatch.setattr(m, "try_host", lambda ref, pw, h: "" if h == "aws-1-eu-west-2.pooler.supabase.com" else "Tenant or user not found")
    assert m.find("abc", "pw")[0] == "aws-1-eu-west-2.pooler.supabase.com"
    monkeypatch.setattr(m, "try_host", lambda ref, pw, h: "password authentication failed")
    host, err = m.find("abc", "pw")
    assert host == "" and "password" in err
    monkeypatch.setattr(m, "try_host", lambda ref, pw, h: "Tenant or user not found")
    assert m.find("abc", "pw")[0] == ""


def test_dead_postgres_falls_back_to_sqlite(tmp_path, monkeypatch):
    from app.db import Database
    monkeypatch.setenv("FALLBACK_DB_URL", f"sqlite:///{tmp_path}/fb.db")
    d = Database("postgresql://u:p@127.0.0.1:1/db?connect_timeout=2")
    assert d.fallback_reason and d.engine.dialect.name == "sqlite"
    d.create_all()
    monkeypatch.setenv("DB_NO_FALLBACK", "1")
    import pytest
    with pytest.raises(Exception):
        Database("postgresql://u:p@127.0.0.1:1/db?connect_timeout=2")


def test_snapshot_roundtrip_with_mock_blob(tmp_path, monkeypatch):
    import httpx, sqlite3
    from app.services import db_snapshot as sn
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "t")
    path = tmp_path / "a.db"
    c = sqlite3.connect(path); c.execute("create table t(x)"); c.executemany("insert into t values(?)", [(i,) for i in range(2000)]); c.commit(); c.close()
    url, secret, store = f"sqlite:///{path}", "k" * 32, {}

    def handler(req: httpx.Request):
        if req.method == "PUT":
            store["blob"] = req.content
            return httpx.Response(200, json={"url": "https://x/blob"})
        if req.url.host == "blob.vercel-storage.com":
            return httpx.Response(200, json={"blobs": [{"pathname": sn.NAME, "url": "https://x/blob", "uploadedAt": "2026"}]})
        return httpx.Response(200, content=store["blob"])
    cl = httpx.Client(transport=httpx.MockTransport(handler))
    st = {}
    assert sn.snapshot_once(url, secret, st, cl) == "saved" and sn.snapshot_once(url, secret, st, cl) == "unchanged"
    assert b"SQLite format" not in store["blob"]  # encrypted
    path.unlink()
    assert sn.restore_if_missing(url, secret, cl) == "restored"
    assert sqlite3.connect(path).execute("select count(*) from t").fetchone()[0] == 2000
    assert sn.restore_if_missing(url, secret, cl) == "local file present"


def test_dead_server_push_guard_only_blocks_identical_code():
    import inspect
    from app.services import launch
    src = inspect.getsource(launch.auto_sync)
    assert '_recently(db, "unreach_push_ts") and S.get(db, "host_pushed_hash", "") == gitpush.fingerprint()' in src
