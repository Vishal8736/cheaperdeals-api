"""v24.49: fewer queries per page, businesses pushed to the Render server, clearer diagnostics."""
import re
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.config import Config
from app.main import create_app
from app.services import activity, launch
from app.services import settings_service as S
from app.services import shopcfg as C
from tests.conftest import db_url_for

KEY = "k" * 32


def _app(tmp_path, name="v"):
    cfg = Config(app_env="test", database_url=db_url_for(tmp_path, name), secret_key="s" * 32, internal_api_key=KEY, admin_username="owner$$x",
                 admin_password="test-pass-$$&&-9", timezone="UTC")
    app = create_app(cfg)
    app.state.database.drop_all()
    return app


def test_settings_cache_is_fresh_after_a_write(db):
    for i in range(8):
        S.get(db, f"k{i}", "d")  # past the lookup threshold: the whole table is now cached for this transaction
    S.set_value(db, "zz_probe", "one")
    assert S.get(db, "zz_probe") == "one"
    S.set_value(db, "zz_probe", "two")
    assert S.get(db, "zz_probe") == "two"
    db.commit()
    assert S.get(db, "zz_probe") == "two" and S.get(db, "nope", "dflt") == "dflt"


def test_dashboard_needs_far_fewer_queries(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, follow_redirects=False) as c:
        tok = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/login").text)
        d = {"username": "owner$$x", "password": "test-pass-$$&&-9"}
        if tok:
            d["csrf_token"] = tok.group(1)
        assert c.post("/login", data=d).status_code == 303
        qs = []
        event.listen(app.state.database.engine, "before_cursor_execute", lambda conn, cur, st, p, ctx, em: qs.append(st))
        assert c.get("/").status_code == 200
        single = [q for q in qs if q.lstrip().startswith("SELECT settings.") and "WHERE settings." in q]
        assert len(single) <= 8 and len(qs) < 70, (len(qs), len(single))
    app.state.database.drop_all()


def test_internal_businesses_switches_on_and_off(tmp_path):
    app = _app(tmp_path, "b")
    with TestClient(app, follow_redirects=False) as c:
        r = c.post("/internal/businesses", json={"on": ["affiliate", "pod", "bogus"]}, headers={"X-Internal-Key": KEY})
        assert r.status_code == 200 and r.json()["on"] == ["affiliate", "pod"]
        r = c.post("/internal/businesses", json={"on": ["ebook"]}, headers={"X-Internal-Key": KEY})
        assert r.json()["on"] == ["ebook"]
        assert c.post("/internal/businesses", json={"on": ["pod"]}).status_code in (401, 403)
    app.state.database.drop_all()


def test_sync_businesses_pushes_once_per_change(db, monkeypatch):
    sent = []

    class R:
        status_code = 200
        def json(self): return {"ok": True}

    class Cl:
        def post(self, url, json=None, headers=None, timeout=0):
            sent.append((url, json)); return R()

    monkeypatch.setattr(C, "client", lambda: Cl())
    monkeypatch.delenv("RENDER", raising=False)
    S.set_value(db, "host_render_url", "https://x.onrender.com")
    C.save_secret(db, "host_internal_key_enc", KEY)
    db.commit()
    assert launch.sync_businesses(db) == "set" and sent[-1] == ("https://x.onrender.com/internal/businesses", {"on": ["affiliate", "pod"]})
    assert launch.sync_businesses(db) == "same" and len(sent) == 1
    S.set_value(db, "host_biz_on", "affiliate,pod,ebook")
    db.commit()
    assert launch.sync_businesses(db) == "set" and sent[-1][1] == {"on": ["affiliate", "ebook", "pod"]}


def test_report_explains_closed_pod_and_lists_alerts(db):
    from app.models import Alert
    db.add(Alert(level="error", source="supplier", message="CJ key expired", resolved=False))
    db.commit()
    txt = activity.report(db)
    assert "KHULE ALERTS" in txt and "CJ key expired" in txt
    S.set_value(db, "biz_pod_on", "false"); db.commit()
    assert "POD business BAND hai" in activity.report(db)
    S.set_value(db, "biz_pod_on", "true"); db.commit()
    assert "POD business BAND hai" not in activity.report(db)
