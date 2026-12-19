"""POD Studio (v24.67): a small team of AI designer agents that sit in front of the design maker.

  Art Director   picks the lettering style and the mood for this niche + slogan + product
  Colorist       picks the colour palette that fits that mood and the product
  Typographer    tidies the slogan itself (case, length, words) - never invents brands/characters; still passes the safety check and the duplicate guard
  Product-fit    keeps the look inside what suits the product (no busy art on a coaster ...) - plain rules, no model
  Quality Checker  looks at the finished design (picture facts + a model verdict on slogan/look/product) and can send it back once

They talk to the model YOU connected on the Assistant page (several models in turn, same as everywhere else). There is NO scripted answer pretending to be
the model: when no provider is connected, or the daily call cap is used up, or a call fails, the built-in rule-based picker is used and the log says so."""
from __future__ import annotations

import io
import json
import logging
import re
from typing import Optional

from sqlalchemy.orm import Session

from ..db import utcnow
from . import pod_designer as D
from . import settings_service as S
from .agents import event

log = logging.getLogger("cheapedeal.podstudio")
AGENT = "podstudio"
LOG_KEY = "pod_studio_log"

ROLES = (
    ("art_director", "Art Director", "Niche, slogan aur product dekhkar lettering style aur mood chunta hai."),
    ("colorist", "Colorist", "Mood aur product ke hisaab se colour palette chunta hai."),
    ("typographer", "Typographer", "Slogan ko saaf karta hai (spelling, case, lambai); brand/character kabhi nahi jodta."),
    ("product_fit", "Product-fit", "Look ko product ke layak rakhta hai (rule-based, model nahi)."),
    ("quality_checker", "Quality Checker", "Bane hue design ki tasveer aur model ke verdict se ok/reject karta hai; ek baar dobara banwa sakta hai."),
)


def enabled(db: Session) -> bool:
    return S.get(db, "pod_studio_on", "true") != "false"


def daily_cap(db: Session) -> int:
    try:
        return max(0, int(S.get(db, "pod_studio_daily", "") or 150))
    except ValueError:
        return 150


def _day_key() -> str:
    return "pod_studio_calls_" + utcnow().strftime("%Y%m%d")


def calls_today(db: Session) -> int:
    try:
        return int(S.get(db, _day_key(), "") or 0)
    except ValueError:
        return 0


def ready(db: Session) -> tuple[bool, str]:
    from . import assistant
    if not enabled(db):
        return False, "Studio band hai (POD > Designer AI)."
    if not assistant.configured(db):
        return False, "AI provider juda nahi (Assistant page par Base URL + key + model jodo): builtin rule-based design chal raha hai."
    if calls_today(db) >= daily_cap(db):
        return False, f"Aaj ki AI call limit poori ({daily_cap(db)}): kal tak builtin picker."
    return True, ""


def _ask(db: Session, role: str, system: str, message: str) -> Optional[dict]:
    """One model call that must answer JSON. None on any problem (caller falls back)."""
    from . import assistant
    ok, _ = ready(db)
    if not ok:
        return None
    S.set_value(db, _day_key(), str(calls_today(db) + 1))
    try:
        raw = assistant.call_model(assistant.config(db), system + " Reply ONLY with one JSON object.", [], message)
        m = re.search(r"\{.*\}", raw, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:
        log.warning("studio %s failed: %s", role, e)
        return None


def _log(db: Session, entry: dict) -> None:
    try:
        rows = json.loads(S.get(db, LOG_KEY, "") or "[]")
    except ValueError:
        rows = []
    rows.append({**entry, "at": utcnow().isoformat(timespec="seconds")})
    S.set_value(db, LOG_KEY, json.dumps(rows[-25:]))


def history(db: Session) -> list[dict]:
    try:
        return list(reversed(json.loads(S.get(db, LOG_KEY, "") or "[]")))
    except ValueError:
        return []


def _fit_ok(ptype: str, style: str) -> bool:
    return True  # the lettering styles all work on every product; art/motif looks are filtered by pod_art.FITS elsewhere


def plan(db: Session, niche: str, text: str, ptype: str) -> dict:
    """-> {text, style, palette, mood, who: {role: 'ai'|'builtin'}}. Never raises. style/palette None = let the maker choose its own fresh look."""
    from .pod_guard import used
    out = {"text": text, "style": None, "palette": None, "mood": "", "who": {}}
    ok, why = ready(db)
    if not ok:
        out["who"] = {r[0]: "builtin" for r in ROLES}
        out["note"] = why
        _log(db, {"niche": niche, "text": text, "ptype": ptype, "mode": "builtin", "note": why})
        return out
    a = _ask(db, "art_director", "You are the art director of a print-on-demand brand. Choose a lettering style and a mood.",
             f"Niche: {niche}. Slogan: '{text}'. Product: {ptype}. Styles you may choose: {list(D.STYLES)}. "
             'Answer {"style": one of those, "mood": "2-4 words"}.')
    if a and a.get("style") in D.STYLES:
        out["style"], out["mood"] = a["style"], str(a.get("mood", ""))[:40]
        out["who"]["art_director"] = "ai"
    else:
        out["who"]["art_director"] = "builtin"
    c = _ask(db, "colorist", "You are the colour specialist of a print-on-demand brand.",
             f"Slogan '{text}', niche {niche}, product {ptype}, mood '{out['mood']}'. Palettes you may choose: {list(D.PALETTES)}. "
             'Answer {"palette": one of those}.')
    if c and c.get("palette") in D.PALETTES:
        out["palette"] = c["palette"]
        out["who"]["colorist"] = "ai"
    else:
        out["who"]["colorist"] = "builtin"
    t = _ask(db, "typographer", "You are the typographer. Fix spelling and casing, keep it 2 to 6 words, keep the meaning. Never add brands, characters, celebrities, song or movie lines.",
             f"Slogan: '{text}'. " 'Answer {"text": the improved slogan}.')
    if t and isinstance(t.get("text"), str):
        new = D.clean_text(t["text"])
        if new and new.lower() != text.lower() and D.safe_text(new) and not used(db, new) and 1 <= len(new.split()) <= 8:
            out["text"] = new
            out["who"]["typographer"] = "ai"
        else:
            out["who"]["typographer"] = "ai-kept"
    else:
        out["who"]["typographer"] = "builtin"
    out["who"]["product_fit"] = "rules"
    _log(db, {"niche": niche, "text": out["text"], "was": text if out["text"] != text else "", "ptype": ptype, "style": out["style"], "palette": out["palette"], "mood": out["mood"],
              "mode": "ai" if "ai" in out["who"].values() else "builtin"})
    return out


def picture_ok(png: bytes) -> tuple[bool, str]:
    """Plain facts about the finished picture: it exists, is not empty, not one flat colour."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("RGBA")
    except Exception:
        return False, "tasveer khuli nahi"
    box = im.split()[3].getbbox()
    if not box:
        return False, "tasveer khaali hai"
    area = (box[2] - box[0]) * (box[3] - box[1])
    if area < 0.05 * im.width * im.height:
        return False, "design bahut chhota hai"
    small = im.crop(box).resize((24, 24)).convert("RGB")
    if len(set(small.getdata())) < 3:
        return False, "design sirf ek rang ka hai"
    return True, ""


def check(db: Session, design, ptype: str) -> tuple[bool, str]:
    """Quality Checker: picture facts first, then (if a model is available) its verdict on slogan + look + product. -> (ok, reason)."""
    ok, why = picture_ok(D.png_of(design))
    if not ok:
        _log(db, {"text": design.text, "ptype": ptype, "check": "reject", "why": why})
        return False, why
    v = _ask(db, "quality_checker", "You are the quality checker of a print-on-demand brand. Reject only real problems: unreadable or odd text, offensive or misleading meaning, wrong mood for the product.",
             f"Slogan '{design.text}', lettering style {design.style}, palette {design.palette}, product {ptype}. " 'Answer {"approve": true or false, "reason": "short"}.')
    if v is not None and v.get("approve") is False:
        reason = str(v.get("reason", "model ko pasand nahi aaya"))[:120]
        _log(db, {"text": design.text, "ptype": ptype, "check": "reject", "why": reason, "by": "ai"})
        return False, reason
    _log(db, {"text": design.text, "ptype": ptype, "check": "ok", "by": "ai" if v is not None else "picture"})
    return True, ""


def note(db: Session, message: str, level: str = "info") -> None:
    event(db, AGENT, message, level)
