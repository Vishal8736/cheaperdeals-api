"""Ads DRAFT planner (v24). Writes ad copy (headline/body/CTA) and a suggested daily budget from our own product/ebook facts.
It never talks to Google Ads or Meta Ads: we hold no ad-account token here and never spend a rupee/dollar automatically. You
copy a draft into Google Ads Editor / Meta Ads Manager yourself, or export the list as CSV (Google Ads bulk-upload-style columns)
and import it there. Running paid ads is real financial risk (budget can be lost to clicks with no sale) - review every draft first."""
from __future__ import annotations

import csv
import io
import json
import re
from decimal import Decimal

from sqlalchemy.orm import Session

from ..models import AdDraft, Ebook, Product
from . import business as BZ
from . import settings_service as S
from . import traffic as T

MAX_PER_RUN = 3
SYSTEM = ("You write a short Google/Meta search ad for a small shop, from ONLY the facts in FACTS. Never invent discounts, reviews, ratings, stock claims or "
          "guarantees; no \"best\"/\"#1\" claims we cannot back. Reply as JSON: {\"headline\": \"<max 30 chars>\", \"primary_text\": \"<max 90 chars, one benefit>\", "
          "\"description\": \"<max 90 chars>\"}.")


def config(db: Session) -> dict:
    return {"daily": max(0, min(10, int(S.get(db, "ads_daily", "2") or 2))), "default_budget": Decimal(S.get(db, "ads_default_budget", "5.00") or "5.00"),
            "priority_on": S.get(db, "content_priority_on", "false") == "true"}


def template_copy(title: str, price_usd: str) -> tuple[str, str, str]:
    headline = title[:30]
    primary = f"{title[:40]} - ${price_usd}"[:90]
    desc = "Shop now. Prices and stock can change."[:90]
    return headline, primary, desc


def ai_copy(db: Session, title: str, price_usd: str, description: str):
    from . import assistant
    if not assistant.configured(db):
        return None
    f = {"title": title, "price_usd": price_usd, "description": re.sub(r"\s+", " ", description or "")[:300]}
    try:
        raw = assistant.call_model(assistant.config(db), SYSTEM, [], "FACTS: " + json.dumps(f, ensure_ascii=False)).strip()
        raw = raw[raw.find("{"):raw.rfind("}") + 1]
        d = json.loads(raw)
        h, p, desc = str(d.get("headline", "")).strip()[:30], str(d.get("primary_text", "")).strip()[:90], str(d.get("description", "")).strip()[:90]
    except Exception:
        return None
    return (h, p, desc) if h and p else None


def make_draft(db: Session, *, product: Product | None = None, ebook: Ebook | None = None, platform: str = "google") -> AdDraft | None:
    budget = config(db)["default_budget"]
    if product is not None:
        if db.query(AdDraft).filter(AdDraft.product_id == product.id, AdDraft.platform == platform).first():
            return None
        title, price, desc = product.title, str(Decimal(product.selling_price).quantize(Decimal("0.01"))), product.description or ""
        biz, pid, eid = ("pod" if db.query(Product.id).filter(Product.id == product.id, BZ.product_kinds(db, "pod")).first() else
                         ("affiliate" if product.kind == "affiliate" else "dropship")), product.id, None
    elif ebook is not None:
        if db.query(AdDraft).filter(AdDraft.ebook_id == ebook.id, AdDraft.platform == platform).first():
            return None
        title, price, desc = ebook.title, str(Decimal(ebook.price_usd).quantize(Decimal("0.01"))), ebook.description or ""
        biz, pid, eid = "ebook", None, ebook.id
    else:
        return None
    ai = ai_copy(db, title, price, desc)
    headline, primary, description = ai or template_copy(title, price)
    d = AdDraft(biz=biz, platform=platform, product_id=pid, ebook_id=eid, headline=headline, primary_text=primary, description=description,
                cta="Shop Now" if platform == "meta" else "Buy Now", daily_budget_usd=budget, source="ai" if ai else "template", status="draft")
    db.add(d)
    db.flush()
    return d


def run(db: Session) -> dict:
    c = config(db)
    cap = c["daily"]
    made = 0
    if cap:
        products = db.query(Product).filter(Product.listing_status == "listed", Product.active.is_(True)).order_by(Product.id.desc()).limit(40).all()
        if c["priority_on"]:  # v24.4, opt-in: best-performing products (views + sales) get a draft first
            from . import pageviews as PV
            products = PV.rank_products(db, products)
        for p in products:
            if made >= cap:
                break
            if make_draft(db, product=p) is not None:
                made += 1
        if made < cap:
            for e in db.query(Ebook).filter(Ebook.status == "listed").order_by(Ebook.id.desc()).limit(20).all():
                if made >= cap:
                    break
                if make_draft(db, ebook=e) is not None:
                    made += 1
    return {"made": made}


def to_csv(db: Session) -> str:
    """Google Ads bulk-upload-style columns, so a draft can be pasted/imported into Ads Editor. You still create the campaign and pay for clicks yourself."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Platform", "Business", "Headline", "Primary text", "Description", "Call to action", "Suggested daily budget (USD)", "Final URL"])
    for d in db.query(AdDraft).order_by(AdDraft.id.desc()).limit(500).all():
        url = T.site(db, d.biz) or ""
        w.writerow([d.platform, d.biz, d.headline, d.primary_text, d.description, d.cta, str(d.daily_budget_usd), (url + "/") if url else ""])
    return buf.getvalue()
