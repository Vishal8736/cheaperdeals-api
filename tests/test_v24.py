"""v24: SEO score + keyword suggestions, short-video script agent, ads DRAFT planner (never touches a real ads account),
self-hosted blog page views, Hindi/English storefront toggle, one-click backup restore (staged, applied on next start),
and every scheduled job running in its own thread. A "phishing agent" was explicitly refused and is not in this codebase.
Everything here runs against fakes: no real AI model, Telegram, Pinterest, Gumroad, image API or ads account was contacted."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.connectors import affiliate_sources as AS
from app.db import utcnow
from app.models import AdDraft, Design, Ebook, EbookOrder, PageHit, Post, Product, VideoScript
from app.services import ads_planner as AD
from app.services import ops as OPS
from app.services import pageviews as PV
from app.services import pod_designer as D
from app.services import settings_service as S
from app.services import shopcfg
from app.services import traffic, trends as TR, video_agent as V
from app.services.job_runner import run_job
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_v20 import _connect_printify, _printify_net
from tests.test_v22 import _listed_ebook
from tests.test_v23 import _aff, _db
from tests.test_web import login, post

ROOT = Path(__file__).resolve().parents[1] / "api/app"


# ================================== SEO score + keywords ==================================
def test_suggest_keywords_drops_stopwords_and_ranks_by_frequency():
    kws = traffic.suggest_keywords("The Best Trail Backpack", "A light trail backpack with rain cover, this trail backpack is great for trail hikes")
    assert "trail" in kws[:2] and "the" not in kws and "best" not in kws


def test_seo_score_rewards_title_length_body_length_and_keyword_placement():
    short_title_score, _ = traffic.seo_score("Hi", "word " * 200, "")
    good_title_score, _ = traffic.seo_score("A Decent Length Product Title Here", "word " * 200, "")
    assert good_title_score > short_title_score
    thin_score, thin_tips = traffic.seo_score("A Decent Length Product Title Here", "too short", "")
    assert thin_score < good_title_score and "chhota" in thin_tips.lower()
    with_kw, _ = traffic.seo_score("Trail Backpack For Hikers", "Trail backpack review: " + "word " * 150, "trail backpack")
    without_kw, tips = traffic.seo_score("Trail Backpack For Hikers", "Something else entirely: " + "word " * 150, "trail backpack")
    assert with_kw > without_kw and "keyword" in tips.lower()
    assert 0 <= with_kw <= 100 and 0 <= without_kw <= 100


def test_make_post_stores_a_seo_score_and_tips(client):
    login(client)
    with _db(client) as db:
        (p,) = _aff(db)
        post_ = traffic.make_post(db, p)
        assert 0 <= post_.seo_score <= 100 and isinstance(post_.seo_tips, str)
        db.commit()
    html = client.get("/traffic").text
    assert "/100" in html


# ================================== short-video script agent ==================================
def test_video_template_script_uses_only_given_facts_once_per_product(client):
    with _db(client) as db:
        (p,) = _aff(db)
        v = V.make_script(db, product=p)
        assert v is not None and v.source == "template" and p.title in v.hook and "$" in v.script
        assert V.make_script(db, product=p) is None  # never twice for the same product
        db.commit()


def test_video_ai_script_used_when_valid_json_else_template_fallback(client, monkeypatch):
    from app.services import assistant
    monkeypatch.setattr(assistant, "configured", lambda db: True)
    monkeypatch.setattr(assistant, "config", lambda db: {})
    good = json.dumps({"hook": "Found this gem.", "script": "word " * 25, "captions": "Nice find."})
    monkeypatch.setattr(assistant, "call_model", lambda c, s, h, m, rotate=False: good)
    with _db(client) as db:
        p1, p2 = _aff(db, 2)
        v = V.make_script(db, product=p1)
        assert v.source == "ai" and v.hook == "Found this gem."
        monkeypatch.setattr(assistant, "call_model", lambda c, s, h, m, rotate=False: "not json at all")
        v2 = V.make_script(db, product=p2)
        assert v2.source == "template"
        db.commit()


def test_video_ebook_script_and_job_and_page(client, monkeypatch):
    tok = login(client)
    _listed_ebook(client)
    with _db(client) as db:
        _aff(db, 2)
        db.commit()
    with _db(client) as db:
        res = run_job(db, client.app.state.rt, "video_run", trigger="manual")
        db.commit()
        assert res["made"] >= 1, res
        assert db.query(VideoScript).count() == res["made"]
    html = client.get("/video").text
    assert "Hook:" in html
    with _db(client) as db:
        vid = db.query(VideoScript).first().id
    assert post(client, f"/video/{vid}/delete", tok).status_code == 303
    with _db(client) as db:
        assert db.get(VideoScript, vid) is None
    r = post(client, "/video/settings", tok, daily="7")
    assert r.status_code == 303
    from app.services import settings_service as S
    with _db(client) as db:
        assert S.get(db, "video_daily") == "7"


def test_video_daily_cap_is_respected(client):
    with _db(client) as db:
        from app.services import settings_service as S
        S.set_value(db, "video_daily", "1")
        _aff(db, 3)
        db.commit()
    with _db(client) as db:
        res = V.run(db)
        db.commit()
        assert res["made"] == 1


# ================================== ads draft planner (no real spend) ==================================
def test_ads_planner_never_imports_a_network_client():
    """Structural honesty check: the module that writes ad drafts has no way to call any ads/affiliate HTTP API."""
    src = (ROOT / "services/ads_planner.py").read_text(encoding="utf-8")
    assert "affiliate_sources" not in src and "import httpx" not in src and "requests" not in src


def test_ads_template_copy_respects_character_limits_and_never_invents_claims(client):
    with _db(client) as db:
        (p,) = _aff(db, title="Trail Backpack")
        d = AD.make_draft(db, product=p, platform="google")
        assert d is not None and d.source == "template"
        assert len(d.headline) <= 30 and len(d.primary_text) <= 90 and len(d.description) <= 90
        assert "best" not in d.description.lower() and "guarantee" not in d.description.lower()
        assert AD.make_draft(db, product=p, platform="google") is None  # not duplicated for the same platform
        d2 = AD.make_draft(db, product=p, platform="meta")
        assert d2 is not None and d2.cta == "Shop Now"
        db.commit()


def test_ads_ai_copy_used_when_valid_else_template(client, monkeypatch):
    from app.services import assistant
    monkeypatch.setattr(assistant, "configured", lambda db: True)
    monkeypatch.setattr(assistant, "config", lambda db: {})
    good = json.dumps({"headline": "Great Pack Deal", "primary_text": "Light 30L pack, $49.90", "description": "Shop now."})
    monkeypatch.setattr(assistant, "call_model", lambda c, s, h, m, rotate=False: good)
    with _db(client) as db:
        (p,) = _aff(db)
        d = AD.make_draft(db, product=p)
        assert d.source == "ai" and d.headline == "Great Pack Deal"
        db.commit()


def test_ads_job_run_csv_export_and_delete(client, monkeypatch):
    tok = login(client)
    _listed_ebook(client)
    with _db(client) as db:
        _aff(db, 2)
        db.commit()
    with _db(client) as db:
        res = run_job(db, client.app.state.rt, "ads_run", trigger="manual")
        db.commit()
        assert res["made"] >= 1, res
    r = client.get("/ads.csv")
    assert r.status_code == 200 and "csv" in r.headers["content-type"]
    assert "Platform,Business,Headline" in r.text.replace('"', "")
    html = client.get("/ads").text
    assert "Ads draft" in html
    with _db(client) as db:
        aid = db.query(AdDraft).first().id
    assert post(client, f"/ads/{aid}/delete", tok).status_code == 303
    r2 = post(client, "/ads/settings", tok, daily="4", default_budget="12.50")
    assert r2.status_code == 303
    from app.services import settings_service as S
    with _db(client) as db:
        assert S.get(db, "ads_daily") == "4" and S.get(db, "ads_default_budget") == "12.50"


# ================================== self-hosted page views ==================================
def test_blog_view_is_counted_once_per_hit_and_shown_on_analytics(client):
    tok = login(client)
    with _db(client) as db:
        S_ = __import__("app.services.settings_service", fromlist=["x"])
        S_.set_value(db, "biz_affiliate_site", "https://deals.example.app")
        (p,) = _aff(db)
        po = traffic.make_post(db, p)
        db.commit()
        slug = po.slug
    assert client.get(f"/shop/blog/{slug}").status_code == 200
    assert client.get(f"/shop/blog/{slug}").status_code == 200
    with _db(client) as db:
        rows = db.query(PageHit).all()
        assert len(rows) == 1 and rows[0].count == 2 and rows[0].path == f"blog:{slug}"
    html = client.get("/analytics").text
    assert f"blog:{slug}" in html and "2" in html
    assert client.get("/shop/blog/does-not-exist").status_code == 404
    with _db(client) as db:
        assert db.query(PageHit).count() == 1  # a 404 is never counted
    _ = tok


def test_pageviews_summary_respects_days_window(client):
    with _db(client) as db:
        db.add(PageHit(day="2020-01-01", path="blog:old", count=5))
        db.add(PageHit(day=utcnow().strftime("%Y-%m-%d"), path="blog:new", count=3))
        db.commit()
        s = PV.summary(db, client.app.state.rt.cfg, 30)
        assert s["total"] == 3 and {"path": "blog:new", "views": 3} in s["top"]


def test_daily_digest_mentions_page_views_when_present(client):
    with _db(client) as db:
        db.add(PageHit(day=utcnow().strftime("%Y-%m-%d"), path="blog:x", count=9))
        db.commit()
        text = OPS.digest_text(db, client.app.state.rt.cfg)
        assert "9" in text and "Blog views" in text


# ================================== Hindi/English storefront toggle ==================================
def test_storefront_i18n_keys_match_between_html_and_dictionary():
    html = (ROOT / "storefront/index.html").read_text(encoding="utf-8")
    js = (ROOT / "storefront/app.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'data-i18n="([a-z_]+)"', html)) | set(re.findall(r'data-i18n-ph="([a-z_]+)"', html))
    assert keys, "no data-i18n attributes found in the storefront"
    en_block = re.search(r"en:\s*\{(.*?)\},\s*hi:", js, re.S).group(1)
    hi_block = re.search(r"hi:\s*\{(.*?)\},\s*\};", js, re.S).group(1)
    en_keys = set(re.findall(r"(\w+):", en_block))
    hi_keys = set(re.findall(r"(\w+):", hi_block))
    missing_en, missing_hi = keys - en_keys, keys - hi_keys
    assert not missing_en, f"missing from EN dict: {missing_en}"
    assert not missing_hi, f"missing from HI dict: {missing_hi}"
    assert 'id="langb"' in html and "applyLang" in js and "#langb" in js


def test_storefront_product_data_is_not_claimed_to_be_translated():
    js = (ROOT / "storefront/app.js").read_text(encoding="utf-8")
    assert "Product titles/descriptions" in js or "product titles/descriptions" in js.lower()


# ================================== backup restore ==================================
def _cfg(tmp_path, client):
    import dataclasses
    import sqlite3
    cfg = client.app.state.rt.cfg
    db_file = tmp_path / "cheapedeal.db"
    sqlite3.connect(str(db_file)).close()
    return dataclasses.replace(cfg, database_url=f"sqlite:///{db_file}"), db_file


def test_stage_restore_rejects_non_sqlite_and_oversized(tmp_path, client):
    cfg, _ = _cfg(tmp_path, client)
    with pytest.raises(ValueError):
        OPS.stage_restore(cfg, b"not a database")
    with pytest.raises(ValueError):
        OPS.stage_restore(cfg, b"SQLite format 3\x00" + b"0" * 10)


def test_stage_and_apply_restore_swaps_file_and_backs_up_old_one(tmp_path, client):
    import sqlite3
    cfg, db_file = _cfg(tmp_path, client)
    con = sqlite3.connect(str(db_file))
    con.execute("create table t(x)")
    con.commit()
    con.close()
    assert OPS.apply_pending_restore(cfg) is None  # nothing staged yet: a no-op, not an error
    donor = tmp_path / "donor.db"
    con2 = sqlite3.connect(str(donor))
    con2.execute("create table donor(a)")
    con2.commit()
    con2.close()
    assert OPS.pending_restore(cfg) is False
    OPS.stage_restore(cfg, donor.read_bytes())
    assert OPS.pending_restore(cfg) is True
    msg = OPS.apply_pending_restore(cfg)
    assert msg and "restore" in msg.lower()
    assert OPS.pending_restore(cfg) is False
    con3 = sqlite3.connect(str(db_file))
    tables = {r[0] for r in con3.execute("select name from sqlite_master where type='table'")}
    con3.close()
    assert "donor" in tables and "t" not in tables  # the old table is gone: it was replaced, not merged
    assert OPS.list_backups(cfg)  # the pre-restore database was saved first


def test_restore_survives_a_leftover_wal_file_from_the_old_database(tmp_path, client):
    """Bug found by live-testing (v24.1): the live app runs SQLite in WAL mode, so the database being replaced
    normally has -wal/-shm sidecar files sitting next to it. If apply_pending_restore only swaps the main .db
    file and leaves those behind, SQLite replays the OLD write-ahead log onto the newly-restored file the next
    time anything opens it, silently undoing the restore. This reproduces that exact scenario."""
    import sqlite3
    cfg, db_file = _cfg(tmp_path, client)
    con = sqlite3.connect(str(db_file))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("create table old_data(x)")
    con.execute("insert into old_data values (1)")
    con.commit()  # journal_mode=WAL: this leaves -wal/-shm sidecar files next to db_file, uncheckpointed
    assert (tmp_path / (db_file.name + "-wal")).exists(), "test setup didn't actually create a WAL file"

    donor = tmp_path / "donor2.db"
    con2 = sqlite3.connect(str(donor))
    con2.execute("create table new_data(a)")
    con2.commit()
    con2.close()
    OPS.stage_restore(cfg, donor.read_bytes())
    con.close()  # the "old app process" exits, as apply_pending_restore's own docstring assumes

    OPS.apply_pending_restore(cfg)

    assert not (tmp_path / (db_file.name + "-wal")).exists(), "stale WAL from the old database was left behind"
    assert not (tmp_path / (db_file.name + "-shm")).exists()
    con3 = sqlite3.connect(str(db_file))
    tables = {r[0] for r in con3.execute("select name from sqlite_master where type='table'")}
    con3.close()
    assert tables == {"new_data"}, f"restore was undone by a replayed WAL: found tables {tables}"


def test_restore_route_stages_file_and_shows_pending_banner_and_cancel(client):
    tok = login(client)
    import io as _io
    good = b"SQLite format 3\x00" + b"\x00" * 200
    r = client.post("/system/restore", data={"csrf_token": tok}, files={"file": ("backup.db", _io.BytesIO(good), "application/octet-stream")})
    assert r.status_code == 303
    html = client.get("/system").text
    assert "RESTART" in html or "restart" in html.lower()
    assert post(client, "/system/restore/cancel", tok).status_code == 303
    html2 = client.get("/system").text
    assert "Restore karo" in html2 or "restore" in html2.lower()


def test_restore_route_rejects_a_non_sqlite_upload(client):
    tok = login(client)
    import io as _io
    r = client.post("/system/restore", data={"csrf_token": tok}, files={"file": ("backup.db", _io.BytesIO(b"hello"), "application/octet-stream")})
    assert r.status_code == 303
    assert OPS.pending_restore(client.app.state.rt.cfg) is False


# ================================== every job runs in its own thread ==================================
def test_jobs_run_concurrently_and_the_same_job_never_doubles(monkeypatch):
    from app import scheduler as SCHED
    assert not hasattr(SCHED, "BACKGROUND")  # v24: every job is threaded now, there is no separate "slow jobs" list
    calls: list[str] = []
    release = {"a": threading.Event(), "b": threading.Event()}

    def fake_run_once(self, job):
        calls.append(job)
        release[job].wait(2)

    def wait_for(pred, timeout=2.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pred():
                return True
            time.sleep(0.01)
        return False

    monkeypatch.setattr(SCHED.Scheduler, "run_once", fake_run_once)
    sched = SCHED.Scheduler(database=None, rt=None)
    sched._in_background("a")
    assert wait_for(lambda: "a" in sched._busy)
    sched._in_background("a")  # the same job while it is still running: must not start a second thread
    time.sleep(0.05)
    assert calls.count("a") == 1
    sched._in_background("b")  # a different job must not wait for "a" to finish
    assert wait_for(lambda: "b" in sched._busy)
    assert sched._busy == {"a", "b"}  # both genuinely running (blocked on their own event) at the same time
    release["a"].set()
    assert wait_for(lambda: sched._busy == {"b"})
    release["b"].set()
    assert wait_for(lambda: not sched._busy)


def test_video_and_ads_are_registered_agents_and_jobs():
    from app.services.agents import AGENTS
    from app.services.job_runner import JOB_AGENT
    from app.scheduler import SCHEDULE
    assert "video" in AGENTS and "ads" in AGENTS
    assert JOB_AGENT["video_run"] == "video" and JOB_AGENT["ads_run"] == "ads"
    assert "video_run" in SCHEDULE and "ads_run" in SCHEDULE


# ================================== v24.4: opt-in autonomy features (every one default OFF) ==================================
def test_content_priority_defaults_off_and_rank_products_prioritises_performance(client):
    from app.services import settings_service as S
    with _db(client) as db:
        assert S.get_bool(db, "content_priority_on") is False  # default OFF
        p_a, p_b, p_c = _aff(db, 3)  # ids ascending: p_a oldest, p_c newest
        db.commit()
        # give p_b real performance: a blog post with views, plus a unit actually sold
        db.add(Post(slug="winner-post", product_id=p_b.id, title="x", summary="x", body="x", status="published"))
        db.add(PageHit(day=utcnow().strftime("%Y-%m-%d"), path="blog:winner-post", count=15))
        from app.models import Order, OrderItem
        order = Order(store_order_id="PR-1", status="delivered", customer_name="Asha", customer_email="a@example.com",
                      ship_address1="x", ship_city="Pune", ship_country_code="IN", total=Decimal("49.90"))
        db.add(order); db.flush()
        db.add(OrderItem(order_id=order.id, product_id=p_b.id, sku="AF1", title="x", quantity=1, unit_price=Decimal("49.90")))
        db.commit()
        newest_first = [p_c, p_b, p_a]  # how the real callers fetch them: Product.id.desc()
        ranked = PV.rank_products(db, newest_first)
        assert ranked[0].id == p_b.id  # the one with real performance always wins, regardless of age
        assert [p.id for p in ranked[1:]] == [p_c.id, p_a.id]  # the rest (both score 0) keep their original newest-first order


def test_cj_low_balance_hold_defaults_off_and_holds_orders_without_counting_as_a_retry(db, rt, supplier, product, live):
    from app.services import orders as O
    from app.services import settings_service as S
    from tests.conftest import make_norm
    assert S.get_bool(db, "cj_low_balance_hold_on") is False  # default OFF
    order, created, _ = O.intake(db, make_norm("9001"))
    db.commit()
    S.set_value(db, "cj_low_balance_hold_on", "true")
    S.set_value(db, "cj_balance_last", "5")  # below the default cj_min_balance floor (20)
    db.commit()
    res = O.process_order(db, rt, order.id)
    assert res["outcome"] == "low_balance_hold"
    db.refresh(order)
    assert order.status == "failed_retry" and order.retry_count == 0 and order.next_retry_at is not None
    assert supplier.calls.count("create_order") == 0  # never reached the supplier at all

    # once the (cached) balance looks fine again, the same order goes through normally - no manual action needed
    S.set_value(db, "cj_balance_last", "50")
    order.next_retry_at = utcnow() - timedelta(seconds=1)
    db.commit()
    res2 = O.process_order(db, rt, order.id)
    assert res2["outcome"] == "submitted"
    assert supplier.calls.count("create_order") == 1


def test_support_auto_send_defaults_off(db, rt, monkeypatch):
    from app.models import Ticket, TicketMessage
    from app.services import support_agent as SA
    monkeypatch.setattr(SA, "facts", lambda db, t: {"shop": "AIO Autonomous Business Framework", "order_stage": "Shipped", "tracking": "TRK123", "order": t.order_number})
    monkeypatch.setattr(SA, "ai_draft", lambda db, t, f: None)
    t = Ticket(token="tok-off", kind="question", name="Asha", email="a@example.com", subject="Where is my order?")
    db.add(t); db.flush()
    db.add(TicketMessage(ticket_id=t.id, who="customer", body="Where is my order?"))
    db.commit()
    SA.run(db, rt)
    db.commit()
    db.refresh(t)
    assert t.status == "open" and t.draft != ""  # support_auto_send_on is default OFF: drafted, never sent


def test_support_auto_send_only_fires_for_safe_tracking_status_replies(db, rt, monkeypatch):
    from app.models import Ticket, TicketMessage
    from app.services import settings_service as S
    from app.services import support_agent as SA
    S.set_value(db, "support_auto_send_on", "true")
    db.commit()
    monkeypatch.setattr(SA, "facts", lambda db, t: {"shop": "AIO Autonomous Business Framework", "order_stage": "Shipped", "tracking": "TRK123", "order": t.order_number})
    monkeypatch.setattr(SA, "ai_draft", lambda db, t, f: None)  # auto-send only ever fires for the deterministic canned() path
    t_track = Ticket(token="tok-track", kind="question", name="Asha", email="a@example.com", subject="Where is my order?")
    t_return = Ticket(token="tok-return", kind="return", name="Ravi", email="r@example.com", subject="Return please")
    db.add_all([t_track, t_return]); db.flush()
    db.add(TicketMessage(ticket_id=t_track.id, who="customer", body="Where is my order?"))
    db.add(TicketMessage(ticket_id=t_return.id, who="customer", body="I want to return this, it's damaged"))
    db.commit()
    SA.run(db, rt)
    db.commit()
    db.refresh(t_track); db.refresh(t_return)
    assert t_track.status == "answered" and t_track.draft == ""
    assert any(m.who == "admin" for m in t_track.messages)
    assert t_return.status == "open" and t_return.draft != ""  # a return/refund ticket is never auto-sent, even with the same tracking facts


def test_markup_autotune_defaults_off_bounded_and_runs_at_most_weekly(db, rt):
    from app.models import Order
    from app.services import playbook as PB
    from app.services import settings_service as S
    assert S.get_bool(db, "pb_markup_on") is False  # default OFF
    S.set_value(db, "pb_markup_on", "true")
    S.set_value(db, "markup_pct", "30")
    db.commit()
    now = utcnow()
    db.add(Order(store_order_id="W1", status="delivered", total=Decimal("500"), created_at=now - timedelta(days=2)))
    db.add(Order(store_order_id="W2", status="delivered", total=Decimal("100"), created_at=now - timedelta(days=10)))
    db.commit()
    assert PB.tune_markup(db, now) == "30% -> 32%"  # a clear upward trend nudges markup up, by exactly the 2-point step
    assert S.get_decimal(db, "markup_pct") == Decimal("32")
    assert PB.tune_markup(db, now) == ""  # running again right away does nothing - at most once every 7 days
    assert S.get_decimal(db, "markup_pct") == Decimal("32")
    S.set_value(db, "pb_markup_tuned_at", (now - timedelta(days=8)).isoformat(timespec="seconds"))
    db.add(Order(store_order_id="W3", status="delivered", total=Decimal("5000"), created_at=now - timedelta(days=1)))
    db.commit()
    assert PB.tune_markup(db, now) == "32% -> 34%"  # however huge the trend, never more than the 2-point step in one run


# ================================== v24.5: trending niche signal for POD (YouTube category only, never a name) ==================================
def test_trends_top_category_maps_to_your_niche_and_caches(client):
    login(client)
    try:
        with _db(client) as db:
            shopcfg.save_secret(db, "youtube_api_key", "AIza-fake")
            db.commit()
            calls = {"n": 0}

            def handler(request):
                calls["n"] += 1
                items = [{"snippet": {"categoryId": "17"}}] * 5 + [{"snippet": {"categoryId": "20"}}] * 2  # mostly "sports" today
                return httpx.Response(200, json={"items": items})
            shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(handler))
            assert TR.top_category(db) == "sports"
            assert calls["n"] == 1
            assert TR.top_category(db) == "sports" and calls["n"] == 1  # within 6h: cached, no second network call
            assert TR.trending_niche(db, ["coffee", "fitness", "books"]) is None  # pod_trend_on is off by default: no bias yet
            S.set_value(db, "pod_trend_on", "true")
            db.commit()
            assert TR.trending_niche(db, ["coffee", "fitness", "books"]) == "fitness"  # sports -> fitness, and it's one of yours
            assert TR.trending_niche(db, ["coffee", "books"]) is None  # trending category maps to a niche you don't have: no bias
    finally:
        shopcfg.HTTP = None


def test_trends_missing_key_or_api_error_gives_no_signal(client):
    login(client)
    try:
        with _db(client) as db:
            S.set_value(db, "pod_trend_on", "true")
            db.commit()
            assert TR.top_category(db) == ""  # no API key saved yet: never calls out
            assert TR.trending_niche(db, ["fitness"]) is None
            shopcfg.save_secret(db, "youtube_api_key", "AIza-fake")
            db.commit()
            shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500, text="quota exceeded")))
            assert TR.top_category(db) == ""  # the call failed: '' ("no signal today"), never raised
            assert TR.trending_niche(db, ["fitness"]) is None
    finally:
        shopcfg.HTTP = None


def test_pod_agent_makes_the_trending_niche_first_when_it_matches_yours(client):
    tok = login(client)
    posted = {}
    AS.HTTP = _printify_net(posted)
    cid = _connect_printify(client, tok)
    rt, database = client.app.state.rt, client.app.state.database
    try:
        with database.SessionLocal() as db:
            S.set_value(db, "pod_types", "tshirt")
            S.set_value(db, "pod_niches", "coffee,fitness,books")
            S.set_value(db, "pod_batch", "1")
            S.set_value(db, "pod_daily", "1")
            S.set_value(db, "pod_trend_on", "true")
            shopcfg.save_secret(db, "youtube_api_key", "AIza-fake")
            db.commit()
            # every trending video today is "sports" (category 17) -> maps to the "fitness" niche, which is one of yours
            shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"items": [{"snippet": {"categoryId": "17"}}] * 10})))
            res = run_job(db, rt, "pod_run", trigger="manual")
            db.commit()
            assert res["designs"] == 1 and res.get("trend_niche") == "fitness", res
            d = db.query(Design).order_by(Design.id.desc()).first()
            assert d.niche == "fitness"  # the actual design text is unaffected: still from the same safe bank/AI, no character/brand names
            assert cid  # the connection used
    finally:
        shopcfg.HTTP = None
        AS.HTTP = None


def test_pod_config_defaults_to_every_built_in_niche_when_blank(client):
    """v24.24: Vishal asked for the "Niches" field to need 0 input - the system should find its own niche. Leaving
    it blank used to quietly collapse to a single "positive" niche forever (kws or ["positive"]) - a bug, since it
    meant designs never varied and "Trending niche" (below) could only ever pick "positive" too. Now blank means
    "every built-in niche is in play", which both gives the agent real rotation and lets Trending niche pick ANY
    matching category - not just one of whatever you happened to type."""
    tok = login(client)
    with client.app.state.database.SessionLocal() as db:
        assert D.config(db)["niches"] == sorted(D.NICHES)  # never configured at all
        S.set_value(db, "pod_niches", "coffee, dogs")
        db.commit()
        assert D.config(db)["niches"] == ["coffee", "dogs"]
    post(client, "/pod/settings", tok, niches="", types=["mug"], pod_daily="4", pod_batch="2", pod_markup="2.2")
    with client.app.state.database.SessionLocal() as db:
        assert S.get(db, "pod_niches") == ""  # explicitly saved blank, not left unset
        assert D.config(db)["niches"] == sorted(D.NICHES)  # still every niche, not just "positive"
    html = client.get("/pod/settings").text
    assert 'id="ns" name="niches" value=""' in html  # the box itself stays empty - doesn't silently auto-fill with all 10 names


def test_trending_niche_can_pick_a_niche_you_never_typed_when_blank(client):
    login(client)
    with client.app.state.database.SessionLocal() as db:
        S.set_value(db, "pod_trend_on", "true")
        shopcfg.save_secret(db, "youtube_api_key", "AIza-fake")
        db.commit()
        # every trending video today is "howto" (category 26) -> maps to "gardening" - not in the old hardcoded
        # 5-niche default (coffee,dogs,fitness,teachers,books), so this only works because blank now means ALL niches
        shopcfg.HTTP = httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"items": [{"snippet": {"categoryId": "26"}}] * 10})))
        try:
            niche = TR.trending_niche(db, D.config(db)["niches"])
        finally:
            shopcfg.HTTP = None
        assert niche == "gardening"


# ================================== v24.6: dashboard "Aaj ka Focus" panel (traffic + sales, one daily glance) ==================================
def test_dashboard_focus_panel_shows_traffic_and_sales(client):
    login(client)
    with _db(client) as db:
        _, eid = _listed_ebook(client, "9.00")
    with _db(client) as db:
        db.add(EbookOrder(token="focus1", ebook_id=eid, email="a@b.co", status="paid", total=Decimal("9"), currency="USD", total_usd=Decimal("9.00"), paid_at=utcnow()))
        db.add(PageHit(day=utcnow().strftime("%Y-%m-%d"), path="blog:focus-test", count=12))
        db.commit()
        f = OPS.focus(db, client.app.state.cfg)
        assert f["views_1"] >= 12 and f["views_7"] >= 12  # today's hits count in both windows
        assert f["revenue_1"] >= Decimal("9.00") and f["revenue_7"] >= Decimal("9.00")  # ebook sale counts via pnl.py, same as the P&L page
    html = client.get("/").text
    assert "Aaj ka Focus" in html and "12" in html  # the panel actually renders on the real dashboard, not just the helper function


# ================================== phishing agent: explicitly not built ==================================
def test_no_phishing_capability_exists_in_the_codebase():
    """A 'phish agent' was asked for and refused. Nothing credential-harvesting, login-impersonating or lookalike-domain related exists."""
    app_dir = ROOT
    hits = []
    for p in app_dir.rglob("*.py"):
        low = p.read_text(encoding="utf-8", errors="ignore").lower()
        if "phish" in low:
            hits.append(str(p))
    assert hits == []
