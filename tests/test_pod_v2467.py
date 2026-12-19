"""v24.67: AI designer team (POD Studio), per-framework live workflow + agents pages."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app
from app.models import Design
from app.services import assistant, pod_designer as D, pod_studio as ST


def _fake_ai(monkeypatch, answers):
    calls = []
    monkeypatch.setattr(assistant, "configured", lambda db: True)
    monkeypatch.setattr(assistant, "config", lambda db: {})

    def call(c, system, hist, message, rotate=False):
        calls.append(system)
        for k, v in answers.items():
            if k in system:
                return v if isinstance(v, str) else json.dumps(v)
        raise RuntimeError("no answer")
    monkeypatch.setattr(assistant, "call_model", call)
    return calls


def test_plan_without_provider_is_builtin_and_says_so(db, monkeypatch):
    monkeypatch.setattr(assistant, "configured", lambda db: False)
    p = ST.plan(db, "gym", "Sweat Now Shine Later", "tshirt")
    assert p["style"] is None and p["palette"] is None and p["text"] == "Sweat Now Shine Later"
    assert set(p["who"].values()) == {"builtin"} and "provider" in p["note"]
    assert ST.history(db)[0]["mode"] == "builtin"


def test_plan_uses_the_model_and_guards_its_answers(db, monkeypatch):
    style, pal = D.STYLES[1], list(D.PALETTES)[2]
    calls = _fake_ai(monkeypatch, {"art director": {"style": style, "mood": "bold"}, "colour specialist": {"palette": pal},
                                   "typographer": {"text": "Sweat Now, Shine Later"}})
    p = ST.plan(db, "gym", "sweat now shine later", "mug")
    assert (p["style"], p["palette"], p["mood"]) == (style, pal, "bold")
    assert p["text"] == "Sweat Now Shine Later" or p["text"].lower().startswith("sweat now")
    assert len(calls) == 3 and ST.calls_today(db) == 3


def test_model_cannot_invent_styles_or_unsafe_text(db, monkeypatch):
    _fake_ai(monkeypatch, {"art director": {"style": "hacker-style", "mood": "x"}, "colour specialist": {"palette": "nope"}, "typographer": {"text": "Nike Just Do It"}})
    p = ST.plan(db, "gym", "Lift Heavy", "tshirt")
    assert p["style"] is None and p["palette"] is None and p["text"] == "Lift Heavy"


def test_model_failure_and_daily_cap_fall_back(db, monkeypatch):
    _fake_ai(monkeypatch, {})  # every call raises
    p = ST.plan(db, "gym", "Lift Heavy", "tshirt")
    assert p["style"] is None and p["who"]["art_director"] == "builtin"
    from app.services import settings_service as S
    S.set_value(db, "pod_studio_daily", "0")
    ok, why = ST.ready(db)
    assert not ok and "limit" in why
    S.set_value(db, "pod_studio_daily", "150")
    S.set_value(db, "pod_studio_on", "false")
    assert not ST.ready(db)[0]


def test_quality_checker_picture_and_model(db, monkeypatch):
    d = D.make_design(db, "gym", "Lift Heavy Daily", "builtin", art=False)
    monkeypatch.setattr(assistant, "configured", lambda db: False)
    assert ST.check(db, d, "tshirt") == (True, "")
    _fake_ai(monkeypatch, {"quality checker": {"approve": False, "reason": "text odd"}})
    ok, why = ST.check(db, d, "tshirt")
    assert not ok and why == "text odd"
    empty = Design(token="e1", text="x", style="stack", palette="sunrise", png=b"not a png")
    assert ST.check(db, empty, "mug")[0] is False


def _login(tmp_path):
    cfg = Config(app_env="test", database_url=f"sqlite:///{tmp_path}/f.db", secret_key="s" * 32, internal_api_key="k" * 32,
                 admin_username="owner$$x", admin_password="test-pass-$$&&-9", timezone="UTC")
    return create_app(cfg)


def test_framework_pages_live_workflow_and_studio(tmp_path):
    app = _login(tmp_path)
    with TestClient(app) as c:
        c.post("/login", data={"username": "owner$$x", "password": "test-pass-$$&&-9"})
        for key in ("affiliate", "dropship", "pod", "ebook"):
            for path in (f"/fw/{key}", f"/fw/{key}/agents"):
                r = c.get(path)
                assert r.status_code == 200 and ("Live workflow" in r.text) and ("Abhi chalao" in r.text if path.endswith("agents") else True), path
            r = c.get(f"/partials/fw/{key}?tab=agents")
            assert r.status_code == 200 and "agent" in r.text
        assert c.get("/fw/nope").status_code == 404
        r = c.get("/fw/pod")
        assert "Designer AI" in r.text and "Designs (aaj)" in r.text  # POD tab bar + live step counts
        assert "AI designer team" in c.get("/fw/pod/agents").text or "POD Designer AI" in c.get("/fw/pod/agents").text
        r = c.get("/pod/studio")
        assert r.status_code == 200 and "Test brief" in r.text and "builtin picker" in r.text
        tok = re.search(r'name="csrf[^"]*" value="([^"]+)"', r.text)
        t = tok.group(1) if tok else ""
        r = c.post("/pod/studio/settings", data={"csrf_token": t, "on": "off", "cap": "40"}, follow_redirects=True)
        assert "Band" in r.text and 'value="40"' in r.text
        r = c.post("/pod/studio/test", data={"csrf_token": t, "niche": "gym", "text": "Lift Heavy", "ptype": "canvas"}, follow_redirects=True)
        assert "Jawab" in r.text
        # menu: a live-workflow link per framework (only the businesses that are ON)
        home = c.get("/").text
        assert "/fw/affiliate" in home
        # run button: ebook is off -> a clear message, nothing runs
        r = c.post("/fw/ebook/run/ebook_run", data={"csrf_token": t}, follow_redirects=True)
        assert r.status_code == 200 and "band" in r.text
        assert c.post("/fw/ebook/run/pod_run", data={"csrf_token": t}).status_code == 404


def test_pod_agent_uses_the_team_and_redoes_a_rejected_design(db, monkeypatch):
    from app.models import Connection, PodItem
    from app.services import pod_agent, pod_publish as PP, settings_service as S
    db.add(Connection(kind="supplier", type="pod_printful", name="pf", enabled=True))
    for k, v in (("pod_types", "mug"), ("pod_niches", "positive"), ("pod_batch", "2"), ("pod_daily", "30"), ("paused", "false")):
        S.set_value(db, k, v)
    db.commit()
    style, pal = D.STYLES[2], list(D.PALETTES)[1]
    verdicts = iter([False, True, True])
    calls = _fake_ai(monkeypatch, {"art director": {"style": style, "mood": "calm"}, "colour specialist": {"palette": pal}, "typographer": "{}"})

    def call(c, system, hist, message, rotate=False):
        calls.append(system)
        if "art director" in system:
            return json.dumps({"style": style, "mood": "calm"})
        if "colour specialist" in system:
            return json.dumps({"palette": pal})
        if "quality checker" in system:
            return json.dumps({"approve": next(verdicts), "reason": "odd"})
        return "{}"
    monkeypatch.setattr(assistant, "call_model", call)
    monkeypatch.setattr("app.services.art.try_art", lambda *a, **k: None)
    monkeypatch.setattr("app.services.pod_designer._motif", lambda *a, **k: None)
    made = []

    def fake(db_, rt, cfg, design, conn, ptype):
        made.append(design)
        it = PodItem(design_id=design.id, connection_id=conn.id, ptype=ptype, status="listed", title="x")
        db_.add(it)
        db_.flush()
        return it
    monkeypatch.setattr(PP, "publish_item", fake)
    res = pod_agent.run(db, object(), type("C", (), {"public_url": "https://x"})())
    assert res["designs"] == 2 and len(made) == 2
    assert made[1].style == style and made[1].palette == pal  # second design kept the AI look
    assert any(r["check"] == "reject" for r in ST.history(db) if r.get("check"))
    assert db.query(Design).count() == 2  # the rejected one was removed, not kept
