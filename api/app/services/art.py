"""AI art for POD designs (v23). Talks to any OpenAI-compatible IMAGE endpoint (POST {base}/v1/images/generations) with your own key. Off by default; every picture costs
money at your provider, so there is a daily cap. The result gets its plain background removed (edge flood-fill, so white INSIDE the picture stays) and is centred on the print
canvas. Prompts never carry brands, characters, celebrities or real people (same blocklist as the text designs); if the call fails the agent falls back to a typography design.
Honest limits: request/response shape written from the public OpenAI images API, not run against a real provider here; AI art is not copyright-checked, so look at the
picture before you sell it (new AI designs are listed like any other design: use the Designs list on the POD page to review)."""
from __future__ import annotations

import base64
import io
import json
import logging

from PIL import Image, ImageDraw
from sqlalchemy.orm import Session

from ..connectors import affiliate_sources as AS
from ..models import Design, utcnow
from . import pod_designer as D
from . import settings_service as S
from . import traffic as T

log = logging.getLogger("cheapedeal.pod")
CANVAS_W, CANVAS_H = D.W, D.H
MAX_IMG = 15 * 1024 * 1024
STYLE = ("Original flat vector-style illustration for a print-on-demand product, bold clean shapes, limited colour palette, centred subject, plain pure white background, "
         "no text, no letters, no logos, no brand names, no cartoon or film characters, no real people, no watermark.")


class ArtError(Exception):
    pass


def _key(db: Session) -> str:
    """Own art key, else (v24.51) the key you already gave the AI Gateway for the provider whose address is the art address (OpenAI by default)."""
    k = T._secret(db, "art_api_key")
    if k:
        return k
    from urllib.parse import urlparse
    from . import aigw
    host = urlparse(S.get(db, "art_base_url", "https://api.openai.com")).hostname or ""
    for p in aigw.providers(db):
        if p["has_key"] and (urlparse(p["base"]).hostname or "") == host:
            return p["key"]
    return ""


def config(db: Session) -> dict:
    # v24.51: ON unless you switch it off (it still needs a key, and is capped per day)
    return {"on": S.get(db, "pod_ai_art", "") not in ("0", "false"), "base": S.get(db, "art_base_url", "https://api.openai.com").strip().rstrip("/") or "https://api.openai.com",
            "model": S.get(db, "art_model", "gpt-image-1").strip() or "gpt-image-1", "size": S.get(db, "art_size", "1024x1024").strip() or "1024x1024",
            "daily": max(1, min(30, int(S.get(db, "art_daily", "3") or 3))), "key": bool(_key(db))}


def ready(db: Session) -> bool:
    c = config(db)
    return c["on"] and c["key"]


def made_today(db: Session) -> int:
    day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return db.query(Design).filter(Design.source == "ai-art", Design.created_at >= day).count()


def prompt_for(niche: str, text: str) -> str:
    if not (D.safe_text(niche) and D.safe_text(text)):
        raise ArtError("Niche/text mein brand, character ya celebrity naam hai: art nahi banega.")
    n = niche.lower()
    if n in ("kadhai", "embroidery"):
        return ("Original hand embroidery style illustration for a print-on-demand product: visible stitches and thread texture, traditional Indian folk-embroidery inspired floral or "
                f"geometric motif, bold clean shapes, centred, plain pure white background, no text, no letters, no logos, no real people. Idea: {text}.")
    if n == "memes":
        return ("Original cute cartoon mascot of my own invention (a simple object with a face and a mood), thick outline, flat colours, centred, plain pure white background, no text, "
                f"no existing characters, no real people, no logos. Mood/idea: {text}.")
    return f"{STYLE} Theme: {niche}. Idea: {text}."


def cutout(raw: bytes) -> bytes:
    """Remove the plain background connected to the picture's edge, then centre the picture on the print canvas."""
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception:
        raise ArtError("Image samajh nahi aayi (PNG/JPEG nahi).")
    im = im.convert("RGB")
    marker = (255, 0, 255)
    w, h = im.size
    for pt in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        if im.getpixel(pt) != marker:
            ImageDraw.floodfill(im, pt, marker, thresh=40)
    rgba = im.convert("RGBA")
    px = rgba.load()
    for y in range(h):
        for x in range(w):
            if px[x, y][:3] == marker:
                px[x, y] = (0, 0, 0, 0)
    box = rgba.split()[3].getbbox()
    if box:
        rgba = rgba.crop(box)
    scale = min((CANVAS_W * 0.86) / rgba.width, (CANVAS_H * 0.80) / rgba.height)
    rgba = rgba.resize((max(1, int(rgba.width * scale)), max(1, int(rgba.height * scale))), Image.LANCZOS)
    canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    canvas.paste(rgba, ((CANVAS_W - rgba.width) // 2, (CANVAS_H - rgba.height) // 2), rgba)
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def generate(db: Session, niche: str, text: str) -> bytes:
    """-> print-ready PNG bytes, or raises ArtError."""
    c = config(db)
    key = _key(db)
    if not key:
        raise ArtError("Art API key set nahi hai.")
    body = {"model": c["model"], "prompt": prompt_for(niche, text), "size": c["size"], "n": 1}
    if c["model"].lower().startswith("dall-e"):
        body["response_format"] = "b64_json"
    try:
        AS.public_url(c["base"])
        status, raw = AS.request("POST", c["base"] + "/v1/images/generations", {"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                                 json.dumps(body).encode(), timeout=120.0)
    except Exception as e:
        raise ArtError(f"Art service tak pahunch nahi paye: {str(e)[:120]}")
    if status in (401, 403):
        raise ArtError("Art API key galat ya permission nahi (HTTP %d)." % status)
    if status >= 400:
        raise ArtError(f"Art service ne mana kiya (HTTP {status}).")
    try:
        item = json.loads(raw)["data"][0]
    except Exception:
        raise ArtError("Art service ka jawab samajh nahi aaya.")
    img = None
    if item.get("b64_json"):
        try:
            img = base64.b64decode(item["b64_json"])
        except Exception:
            raise ArtError("Art image decode nahi hui.")
    elif item.get("url"):
        try:
            AS.public_url(item["url"])
            st, img = AS.request("GET", item["url"], {}, None, timeout=60.0)
        except Exception as e:
            raise ArtError(f"Art image download nahi hui: {str(e)[:100]}")
        if st != 200:
            raise ArtError(f"Art image download nahi hui (HTTP {st}).")
    if not img or len(img) > MAX_IMG:
        raise ArtError("Art image khali ya bahut badi hai.")
    return cutout(img)


def try_art(db: Session, niche: str, text: str):
    """-> PNG bytes or None (and the reason is only logged: the caller falls back to a typography design)."""
    if not ready(db) or made_today(db) >= config(db)["daily"]:
        return None
    try:
        return generate(db, niche, text)
    except ArtError as e:
        log.warning("ai art skipped: %s", e)
        return None
