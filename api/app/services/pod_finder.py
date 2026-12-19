"""POD Design Finder (v24.68): searches the internet for designs that are FREE TO PRINT AND SELL, downloads them in bulk and puts them on products.

What it will and will not take (this is a rule, not a setting):
  * only sources that mark a work as public domain / CC0 themselves: The Met Open Access, Art Institute of Chicago (public-domain filter), Openverse (cc0 + pdm,
    illustration/digitised artwork, not mature). Nothing else is ever downloaded - no Google/Pinterest/Etsy/Instagram/stock-site pictures, no logos, no characters;
  * a picture whose title names a brand/character/celebrity (the same BLOCKED list as the slogan maker) or is a portrait / nude / hate symbol is skipped;
  * every pick is written to a provenance log (title, source, licence, link) so you can show where it came from.
It still cannot promise a public-domain scan contains no trademark - the log is there so you can check and remove."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Design, PodItem
from . import pod_designer as D
from . import settings_service as S
from .agents import event

log = logging.getLogger("cheapedeal.podfinder")
AGENT = "podfinder"
LOG_KEY = "pod_finder_log"
UA = {"User-Agent": "AIO-Design-Finder/1.0 (public-domain search)"}
MAX_BYTES = 22 * 1024 * 1024
SOURCES = (
    ("met", "The Met Open Access", "CC0 / public domain (isPublicDomain)"),
    ("aic", "Art Institute of Chicago", "public domain (is_public_domain)"),
    ("openverse", "Openverse", "CC0 / public-domain mark only"),
)
WALL = {"canvas", "framed_poster", "wallpaper", "tapestry", "blanket", "pillow", "towel", "puzzle", "notebook", "desk_mat", "shower_curtain", "apron"}
TERMS = {
    "wall": ("landscape painting", "floral painting", "botanical illustration", "seascape", "mountains", "bird illustration", "japanese woodblock", "pattern textile"),
    "badge": ("animal illustration", "flower", "bird", "butterfly", "vintage emblem", "sun and moon", "fish", "tree"),
}
BAD = re.compile(r"\b(portrait|nude|naked|nazi|swastika|crucifixion|execution|corpse|skull and|slave|war crime)\b", re.I)


def group_of(ptype: str) -> str:
    return "wall" if ptype in WALL else "badge"


def enabled(db: Session) -> bool:
    return S.get(db, "pod_finder_on", "true") != "false"


def share(db: Session) -> int:
    try:
        return max(0, min(100, int(S.get(db, "pod_finder_share", "") or 50)))
    except ValueError:
        return 50


def use_found(db: Session, k: int) -> bool:
    """Of every 100 designs `share` % come from the internet (default 50: every other one), spread evenly."""
    s = share(db)
    return enabled(db) and s > 0 and (k * s) // 100 > ((k - 1) * s) // 100


def _get_json(url: str, params: dict | None = None) -> dict:
    r = httpx.get(url, params=params, headers=UA, timeout=25, follow_redirects=True)
    r.raise_for_status()
    return r.json()


def _get_bytes(url: str) -> bytes:
    with httpx.stream("GET", url, headers=UA, timeout=40, follow_redirects=True) as r:
        r.raise_for_status()
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > MAX_BYTES:
                raise ValueError("file bahut badi")
        return bytes(buf)


def _clean(c: dict) -> bool:
    t = c.get("title", "")
    return bool(t) and bool(c.get("url")) and not D.BLOCKED.search(t.lower()) and not BAD.search(t)


def search_met(q: str, n: int) -> list[dict]:
    ids = (_get_json("https://collectionapi.metmuseum.org/public/collection/v1/search", {"hasImages": "true", "isPublicDomain": "true", "q": q}).get("objectIDs") or [])[: n * 2]
    out = []
    for i in ids:
        try:
            o = _get_json(f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{i}")
        except Exception:
            continue
        if o.get("isPublicDomain") is True and o.get("primaryImage"):
            out.append({"source": "met", "sid": str(i), "title": str(o.get("title", ""))[:160], "url": o["primaryImage"], "license": "CC0 (Met Open Access)", "page": o.get("objectURL", ""),
                        "by": o.get("artistDisplayName", "")})
        if len(out) >= n:
            break
    return out


def search_aic(q: str, n: int) -> list[dict]:
    r = _get_json("https://api.artic.edu/api/v1/artworks/search", {"q": q, "query[term][is_public_domain]": "true", "limit": n * 2, "fields": "id,title,image_id,artist_title,is_public_domain"})
    out = []
    for a in r.get("data") or []:
        if a.get("is_public_domain") is True and a.get("image_id"):
            out.append({"source": "aic", "sid": str(a["id"]), "title": str(a.get("title", ""))[:160], "url": f"https://www.artic.edu/iiif/2/{a['image_id']}/full/1686,/0/default.jpg",
                        "license": "Public domain (AIC)", "page": f"https://www.artic.edu/artworks/{a['id']}", "by": a.get("artist_title") or ""})
        if len(out) >= n:
            break
    return out


def search_openverse(q: str, n: int) -> list[dict]:
    r = _get_json("https://api.openverse.org/v1/images/", {"q": q, "license": "cc0,pdm", "category": "illustration,digitized_artwork", "mature": "false", "page_size": n * 2})
    out = []
    for a in r.get("results") or []:
        if str(a.get("license", "")).lower() in ("cc0", "pdm") and a.get("url"):
            out.append({"source": "openverse", "sid": str(a.get("id", "")), "title": str(a.get("title") or "")[:160], "url": a["url"], "license": str(a["license"]).upper() + " (Openverse)",
                        "page": a.get("foreign_landing_url", ""), "by": a.get("creator") or ""})
        if len(out) >= n:
            break
    return out


SEARCH = {"met": search_met, "aic": search_aic, "openverse": search_openverse}


def _token(c: dict) -> str:
    return "f" + hashlib.sha1(f"{c['source']}:{c['sid']}".encode()).hexdigest()[:30]


def _log(db: Session, entries: list[dict]) -> None:
    try:
        rows = json.loads(S.get(db, LOG_KEY, "") or "[]")
    except ValueError:
        rows = []
    rows += entries
    S.set_value(db, LOG_KEY, json.dumps(rows[-300:]))


def history(db: Session, n: int = 40) -> list[dict]:
    try:
        return list(reversed(json.loads(S.get(db, LOG_KEY, "") or "[]")))[:n]
    except ValueError:
        return []


def provenance(db: Session, token: str) -> Optional[dict]:
    try:
        return next((r for r in json.loads(S.get(db, LOG_KEY, "") or "[]") if r.get("token") == token), None)
    except ValueError:
        return None


def pool_size(db: Session, group: str | None = None) -> int:
    return len(_pool(db, group))


def _pool(db: Session, group: str | None = None) -> list[Design]:
    used = {r[0] for r in db.query(PodItem.design_id).distinct().all()}
    rows = [d for d in db.query(Design).filter(Design.source == "found").order_by(Design.id).all() if d.id not in used]
    return [d for d in rows if group is None or d.niche.endswith("|" + group)]


def _pick(db: Session, cands: list[dict], niche: str, group: str, k: int) -> list[dict]:
    """'Pasand karna': the connected model chooses the best titles for this niche/product; without one, titles that share words with the niche come first."""
    if len(cands) <= k:
        return cands
    from . import pod_studio as ST
    ans = ST._ask(db, "finder", "You choose artwork for a print-on-demand shop. Prefer clean, bold, attractive pictures that print well; avoid dark, crowded or sad ones.",
                  f"Niche '{niche}', product group '{group}'. Pick the {k} best by number from: " + "; ".join(f"{i}: {c['title']}" for i, c in enumerate(cands)) + '. Answer {"pick": [numbers]}.')
    if ans and isinstance(ans.get("pick"), list):
        idx = [i for i in ans["pick"] if isinstance(i, int) and 0 <= i < len(cands)]
        if idx:
            return [cands[i] for i in dict.fromkeys(idx)][:k]
    words = set(re.findall(r"[a-z]{3,}", niche.lower()))
    return sorted(cands, key=lambda c: -len(words & set(re.findall(r"[a-z]{3,}", c["title"].lower()))))[:k]


def _prepare(raw: bytes, group: str) -> Optional[tuple[bytes, int, int]]:
    from PIL import Image, ImageDraw
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
        im = im.convert("RGBA")
    except Exception:
        return None
    if min(im.size) < 900:
        return None
    im.thumbnail((2800, 2800), Image.LANCZOS)
    if group == "badge":  # a round badge: no hard rectangle on a T-shirt / cap / clock
        s = min(im.size)
        im = im.crop(((im.width - s) // 2, (im.height - s) // 2, (im.width + s) // 2, (im.height + s) // 2))
        mask = Image.new("L", im.size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, im.width - 1, im.height - 1), fill=255)
        im.putalpha(mask)
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    data = out.getvalue()
    if len(data) > 4_500_000 and group == "wall":
        im.thumbnail((1900, 1900), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "PNG", optimize=True)
        data = out.getvalue()
    return data, im.width, im.height


def fetch(db: Session, niche: str, group: str, want: int = 4, sources: tuple[str, ...] | None = None) -> dict:
    """Search + choose + download up to `want` new pictures into the pool (Design rows with source 'found', not yet on any product). Never raises."""
    from .pod_guard import used as title_used
    from . import pod_studio as ST
    res = {"got": 0, "tried": 0, "failed": 0, "skipped": 0, "errors": []}
    n0 = db.query(Design).filter(Design.source == "found").count()
    terms = TERMS[group]
    term = terms[n0 % len(terms)]
    order = list(sources or [s[0] for s in SOURCES])
    order = order[n0 % len(order):] + order[: n0 % len(order)]
    q = f"{term} {niche}".strip() if group == "badge" and niche else term
    for src in order:
        if res["got"] >= want:
            break
        try:
            cands = [c for c in SEARCH[src](q, want * 3) if _clean(c)]
        except Exception as e:
            res["errors"].append(f"{src}: {type(e).__name__}")
            continue
        fresh = [c for c in cands if not db.query(Design.id).filter(Design.token == _token(c)).first() and not title_used(db, c["title"])]
        res["skipped"] += len(cands) - len(fresh)
        for c in _pick(db, fresh, niche, group, want - res["got"]):
            res["tried"] += 1
            try:
                prep = _prepare(_get_bytes(c["url"]), group)
            except Exception as e:
                res["failed"] += 1
                res["errors"].append(f"{src}: download {type(e).__name__}")
                continue
            if not prep or not ST.picture_ok(prep[0])[0]:
                res["failed"] += 1
                continue
            png, w, h = prep
            db.add(Design(token=_token(c), niche=f"{niche or 'art'}|{group}"[:80], text=c["title"][:160], style="found", palette=src, width=w, height=h, png=png, source="found"))
            _log(db, [{"token": _token(c), "title": c["title"], "source": src, "license": c["license"], "page": c["page"], "by": c["by"], "at": utcnow().isoformat(timespec="seconds")}])
            res["got"] += 1
        db.flush()
    return res


def next_design(db: Session, niche: str, ptype: str) -> Optional[Design]:
    """A found design for this product (from the pool, else a fresh small fetch), or None. The caller puts it on the product."""
    if not enabled(db):
        return None
    g = group_of(ptype)
    pool = _pool(db, g)
    if not pool:
        r = fetch(db, niche, g, 2)
        if r["errors"]:
            event(db, AGENT, "Design Finder: " + "; ".join(r["errors"][:3]), "warn")
        pool = _pool(db, g)
    return pool[0] if pool else None


def bulk(db: Session, niche: str, group: str, count: int) -> dict:
    """The 'Bulk download' button: fill the pool with up to `count` (max 20) pictures, a few per source call."""
    count = max(1, min(20, count))
    tot = {"got": 0, "tried": 0, "failed": 0, "skipped": 0, "errors": []}
    for _ in range(8):
        if tot["got"] >= count:
            break
        r = fetch(db, niche, group, min(4, count - tot["got"]))
        for k in ("got", "tried", "failed", "skipped"):
            tot[k] += r[k]
        tot["errors"] += r["errors"]
        if r["got"] == 0 and r["tried"] == 0:
            break
    event(db, AGENT, f"Bulk download: {tot['got']} naye design pool me aaye ({tot['failed']} fail, {tot['skipped']} pehle se the).", "ok" if tot["got"] else "warn")
    return tot
