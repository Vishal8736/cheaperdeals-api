"""Short-video / Reels script agent (v24). Writes TEXT only - a hook, a short script, ready captions and hashtags - from our own product/ebook
facts. You still film or generate the actual video yourself (phone, Canva, CapCut, any AI video tool); nothing here creates, uploads or posts a
video. AI model gives a punchier version of the same facts (never invented claims); without one, a plain template does the job."""
from __future__ import annotations

import json
import re
from decimal import Decimal

from sqlalchemy.orm import Session

from ..models import Ebook, Product, VideoScript
from . import business as BZ
from . import settings_service as S

MAX_PER_RUN = 3
HASHTAGS = {"affiliate": "#dealfinds #shopping #offer", "pod": "#printondemand #customdesign #merch",
            "dropship": "#dealfinds #shopping", "ebook": "#ebook #digitaldownload #selfhelp"}
SYSTEM = ("You write a short vertical-video (Reels/Shorts/TikTok) script for a small shop, 25-45 seconds when read aloud (70-120 words). Use ONLY the facts "
          "given in FACTS. Never invent reviews, ratings, discounts, stock levels, brand claims or results. No fake urgency. Reply as JSON: "
          '{"hook": "<one punchy opening line, under 110 chars>", "script": "<the spoken script, short lines>", "captions": "<1-2 sentence on-screen caption text>"}.')


def config(db: Session) -> dict:
    return {"daily": max(0, min(10, int(S.get(db, "video_daily", "3") or 3))), "priority_on": S.get(db, "content_priority_on", "false") == "true"}


def _facts_product(p: Product) -> dict:
    return {"kind": "product", "title": p.title, "price_usd": str(Decimal(p.selling_price).quantize(Decimal("0.01"))), "description": re.sub(r"\s+", " ", p.description or "")[:400]}


def _facts_ebook(e: Ebook) -> dict:
    return {"kind": "ebook", "title": e.title, "price_usd": str(Decimal(e.price_usd).quantize(Decimal("0.01"))), "description": (e.description or "")[:400]}


def template_script(f: dict) -> tuple[str, str, str]:
    if f["kind"] == "ebook":
        hook = f"Struggling to stay on track? {f['title']} might help."
        body = f"{f['title']}. {f['description'][:160]} Only ${f['price_usd']}, instant download.".strip()
    else:
        hook = f"Found this: {f['title']} for ${f['price_usd']}."
        body = f"{f['title']}, about ${f['price_usd']}. {f['description'][:160]}".strip()
    script = f"{hook}\n\n{body}\n\nLink is in our shop - check it out."
    caption = body[:140]
    return hook[:300], script, caption


def ai_script(db: Session, f: dict):
    from . import assistant
    if not assistant.configured(db):
        return None
    try:
        raw = assistant.call_model(assistant.config(db), SYSTEM, [], "FACTS: " + json.dumps(f, ensure_ascii=False)).strip()
        raw = raw[raw.find("{"):raw.rfind("}") + 1]
        d = json.loads(raw)
        hook, script, captions = str(d.get("hook", "")).strip()[:300], str(d.get("script", "")).strip(), str(d.get("captions", "")).strip()[:300]
    except Exception:
        return None
    if not hook or len(re.findall(r"\w+", script)) < 20:
        return None
    return hook, script, captions


def make_script(db: Session, *, product: Product | None = None, ebook: Ebook | None = None) -> VideoScript | None:
    if product is not None:
        if db.query(VideoScript).filter(VideoScript.product_id == product.id).first():
            return None
        f, biz = _facts_product(product), ("pod" if db.query(Product.id).filter(Product.id == product.id, BZ.product_kinds(db, "pod")).first() else
                                            ("affiliate" if product.kind == "affiliate" else "dropship"))
        pid, eid, title = product.id, None, product.title
    elif ebook is not None:
        if db.query(VideoScript).filter(VideoScript.ebook_id == ebook.id).first():
            return None
        f, biz, pid, eid, title = _facts_ebook(ebook), "ebook", None, ebook.id, ebook.title
    else:
        return None
    ai = ai_script(db, f)
    hook, script, captions = ai or template_script(f)
    vs = VideoScript(biz=biz, title=title[:200], product_id=pid, ebook_id=eid, hook=hook, script=script, captions=captions,
                      hashtags=HASHTAGS.get(biz, "#shopping"), source="ai" if ai else "template", status="draft")
    db.add(vs)
    db.flush()
    return vs


def run(db: Session) -> dict:
    c = config(db)
    cap = c["daily"]
    made = 0
    if cap:
        products = db.query(Product).filter(Product.listing_status == "listed", Product.active.is_(True)).order_by(Product.id.desc()).limit(40).all()
        if c["priority_on"]:  # v24.4, opt-in: best-performing products (views + sales) get scripted first
            from . import pageviews as PV
            products = PV.rank_products(db, products)
        for p in products:
            if made >= cap:
                break
            if make_script(db, product=p) is not None:
                made += 1
        if made < cap:
            for e in db.query(Ebook).filter(Ebook.status == "listed").order_by(Ebook.id.desc()).limit(20).all():
                if made >= cap:
                    break
                if make_script(db, ebook=e) is not None:
                    made += 1
    return {"made": made}
