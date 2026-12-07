"""The ebook agent's job: every run it makes a new ebook (AI-written if an AI model is set up, otherwise a printable planner) within the daily cap.
New books wait as DRAFT for your approval unless "auto-list" is on (AI text is a first draft: look at it before customers pay for it)."""
from __future__ import annotations

import re

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Ebook
from . import ebook_writer as W
from . import settings_service as S
from .agents import event


def _topic(db: Session, niche: str) -> str | None:
    have = {t.lower() for (t,) in db.query(Ebook.title).all()}
    for t in W.TOPICS.get(niche, []):
        if t.lower() not in have:
            return t
    t = f"A Practical Beginner's Guide to {niche.title()}"
    return t if t.lower() not in have else None


def run(db: Session, rt, cfg) -> dict:
    if S.get_bool(db, "paused"):
        return {"paused": True}
    try:  # outside-checkout sales (only if a Gumroad token is saved), at most once an hour
        from . import ext_sales
        last = S.get(db, "gumroad_last_sync", "")
        if ext_sales.has_token(db) and (not last or (utcnow() - __import__("datetime").datetime.fromisoformat(last)).total_seconds() > 3600):
            ext_sales.sync_gumroad(db)
    except Exception:
        pass
    c = W.config(db)
    day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    made_today = db.query(Ebook).filter(Ebook.created_at >= day, Ebook.source != "upload").count()
    res = {"made": 0, "listed": 0, "skipped": "", "error": ""}
    if made_today >= c["daily"]:
        return {**res, "skipped": "aaj ki limit poori"}
    n = db.query(Ebook).count()
    niche = c["niches"][n % len(c["niches"])]
    try:
        from . import assistant
        if assistant.configured(db):
            topic = _topic(db, re.sub(r"[^a-z ]", "", niche))
            if topic is None:
                return {**res, "skipped": f"'{niche}' ke topics khatam (naya niche jodo)"}
            e = W.make_ai(db, topic, niche)
        else:
            kind = list(W.PLANNERS)[n % len(W.PLANNERS)]
            title = W.PLANNERS[kind][0].format(n=niche.title())
            if db.query(Ebook).filter(Ebook.title == title).first():
                return {**res, "skipped": "AI model nahi jura aur is niche ke planners ban chuke (AI jodo ya niche badlo)"}
            e = W.make_planner(db, kind, niche)
    except (W.WriterError, ValueError) as ex:
        event(db, "ebook", f"Ebook nahi bana: {ex}", "warn")
        return {**res, "error": str(ex)[:200]}
    db.commit()
    res["made"] = 1
    res["listed"] = 1 if e.status == "listed" else 0
    event(db, "ebook", f"Naya ebook '{e.title}' ({e.pages} pages) bana: " + ("website par laga diya." if e.status == "listed" else "draft hai, Ebook page par approve karo."), "ok")
    return res
