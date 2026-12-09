"""v24.39 activity journal: real counts per framework, organised text, every agent action in the log, hourly digest, page/download/MCP/internal endpoint."""
from __future__ import annotations

from app.models import Design, DiagEvent, Ebook, EbookOrder, PodItem
from app.services import activity, agents, diag
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_web import login


def _db(client):
    return client.app.state.database.SessionLocal()


def _seed(client):
    with _db(client) as db:
        for i in range(3):
            db.add(Design(token=f"t{i}", niche="cats", text=f"Cat {i}", png=b"x", source="ai" if i else "builtin"))
        db.flush()
        d = db.query(Design).first()
        db.add(PodItem(design_id=d.id, connection_id=1, ptype="tshirt", status="listed", title="Cat tee"))
        db.add(PodItem(design_id=d.id, connection_id=1, ptype="mug", status="error", title="Cat mug", error="store missing"))
        e = Ebook(token="e1", title="Book", status="listed", pages=40)
        db.add(e)
        db.flush()
        db.add(EbookOrder(token="o1", ebook_id=e.id, status="paid", total_usd=9))
        db.commit()


def test_counts_are_real_numbers_per_framework(client):
    _seed(client)
    with _db(client) as db:
        c = activity.counts(db, 24)
    assert c["pod"]["designs_total"] == 3 and c["pod"]["designs_by_source"] == {"ai": 2, "builtin": 1}
    assert c["pod"]["items_by_status"] == {"listed": 1, "error": 1} and c["pod"]["items_listed_window"] == 1
    assert c["ebook"]["ebooks_total"] == 1 and c["ebook"]["pages_total"] == 40 and c["ebook"]["paid_orders"] == 1
    assert c["dropship"]["orders_total"] == 0


def test_report_has_a_block_per_framework_and_flags_pod_errors(client):
    _seed(client)
    with _db(client) as db:
        t = activity.report(db, 24)
    for h in ("--- DROPSHIP", "--- POD", "--- EBOOK", "--- AFFILIATE", "--- MARKETING", "--- SUPPORT", "--- AGENTS", "--- DHYAN DENE WALI BAATEN", "PADHNE KA TARIKA"):
        assert h in t
    assert "Designs bane: total 3" in t and "store missing" in t and "POD: 1 item error me hain" in t


def test_empty_pod_is_called_out(client):
    with _db(client) as db:
        assert "POD: abhi tak ek bhi design nahi bana" in activity.report(db, 24)


def test_every_agent_action_is_written_to_the_log(client):
    with _db(client) as db:
        agents.event(db, "pod", "Design banaya: 'Cat Mom' (niche cats)", "ok")
        agents.event(db, "pod", "Printful par list nahi hua", "warn", order_id=7)
    diag.flush()
    with _db(client) as db:
        rows = db.query(DiagEvent).filter(DiagEvent.category == "activity").all()
    msgs = [r.message for r in rows]
    assert any(m.startswith("[pod] Design banaya") for m in msgs)
    assert any("Printful par list nahi hua" in m and "order #7" in m for m in msgs) and any(r.level == "WARNING" for r in rows)


def test_digest_writes_one_line_per_framework(client):
    _seed(client)
    with _db(client) as db:
        lines = activity.log_digest(db)
    diag.flush()
    names = {ln.split(":")[0] for ln in lines}
    assert {"ACTIVITY dropship", "ACTIVITY pod", "ACTIVITY ebook", "ACTIVITY affiliate", "ACTIVITY marketing", "ACTIVITY support"} <= names
    with _db(client) as db:
        assert db.query(DiagEvent).filter(DiagEvent.message.like("ACTIVITY pod: designs 3%")).count() == 1


def test_an_unreadable_block_is_reported_not_fatal(client, monkeypatch):
    monkeypatch.setattr(activity.func, "count", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with _db(client) as db:
        t = activity.report(db, 24)
    assert "padh nahi paya" in t and "--- EBOOK" in t


def test_page_download_and_diagnostics_report_include_the_journal(client):
    _seed(client)
    tok = login(client)
    h = {"Authorization": f"Bearer {tok}"} if tok else {}
    page = client.get("/diagnostics?view=activity", headers=h)
    assert page.status_code == 200 and "Designs bane: total 3" in page.text
    dl = client.get("/diagnostics/activity", headers=h)
    assert dl.status_code == 200 and "--- POD" in dl.text and "attachment" in dl.headers["content-disposition"]
    assert "KAAM KA HISAAB" in client.get("/diagnostics/download", headers=h).text


def test_secrets_never_reach_the_activity_text(client):
    with _db(client) as db:
        agents.event(db, "pod", "token=SUPERSECRET99 failed", "warn")
        t = diag.redact(activity.report(db, 24))
    assert "SUPERSECRET99" not in t


def test_marketing_block_reads_page_hits(client):
    from app.models import PageHit
    from app.db import utcnow
    with _db(client) as db:
        db.add(PageHit(day=f"{utcnow():%Y-%m-%d}", path="blog:x", count=5))
        db.commit()
        c = activity.counts(db, 24)
    assert c["marketing"]["page_hits_window"] == 5 and "error" not in c["marketing"]


def test_pod_says_why_it_made_nothing_once_not_every_30_minutes(client):
    from app.models import AgentEvent
    from app.services import pod_agent
    for _ in range(3):
        with _db(client) as db:
            assert pod_agent.run(db, None, None) == {"none": True}
            db.commit()  # the real job runner commits after every run
    with _db(client) as db:
        rows = db.query(AgentEvent).filter(AgentEvent.agent == "pod").all()
    assert len(rows) == 1 and "koi Printful/Printify connection chalu nahi" in rows[0].message
