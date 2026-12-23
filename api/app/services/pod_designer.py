"""POD designer (v20): makes print designs. Honest scope: these are TEXT designs (slogans in bold lettering, badges, stripes) drawn by code with Pillow,
transparent PNG so they print on dark or light products. They are not AI pictures and not copies of anyone's art. Slogans come from your AI model when one is
connected (told to write original lines, no brands), otherwise from a built-in bank of short generic lines. A blocklist drops anything that names a brand,
a character or a celebrity, because selling those gets stores shut down."""
from __future__ import annotations

import io
import json
import logging
import re
import random
import secrets
from typing import Optional

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy.orm import Session

from ..models import Design
from . import settings_service as S

log = logging.getLogger("cheapedeal.pod")
W, H = 3000, 3600
STYLES = ("stack", "badge", "underline", "retro")
# (main colour, accent colour, outline). The outline is dark so the art stays readable on white AND black products.
PALETTES = {"sunrise": ("#FFB703", "#FB8500", "#14213D"), "lagoon": ("#2EC4B6", "#FF9F1C", "#011627"), "berry": ("#F72585", "#B5179E", "#1B1B2F"),
            "lime": ("#B8F34A", "#38B000", "#10200A"), "sky": ("#4CC9F0", "#4361EE", "#0B132B"), "coral": ("#FF6B6B", "#FFD166", "#2B2D42")}

NICHES = {
    "coffee": ["But First, Coffee", "Powered By Coffee", "Coffee Then Everything", "Brew Crew", "Espresso Yourself", "Decaf Is A Myth"],
    "dogs": ["Dog Mom Energy", "Fur Real Love", "Who Rescued Who", "Dogs Make Me Happy", "Walk More Worry Less", "Paws And Relax"],
    "cats": ["Cat Hair Dont Care", "Purrfectly Imperfect", "Cat Person Club", "Meow Is Enough", "Nap Time Is Sacred", "Whisker Business"],
    "fitness": ["Sweat Now Shine Later", "One More Rep", "Train Insane", "Stronger Every Day", "Gym Hair Dont Care", "Earn Your Rest Day"],
    "gardening": ["Grow Something", "Plant Parent", "Dirt Dont Hurt", "Bloom Where You Are", "Weed Out The Bad Vibes", "Garden Mode On"],
    "teachers": ["Teach Inspire Repeat", "Best Teacher Ever", "Class Is In Session", "Kind Minds Grow", "Teachers Plant Seeds", "Future Is In My Classroom"],
    "travel": ["Wander Often", "Take Me Anywhere", "Lost And Happy", "Pack Light Dream Big", "Passport Ready", "Adventure Mode"],
    "books": ["One More Chapter", "Book Nerd Forever", "Read Dream Repeat", "Lost In A Story", "Bookworm Club", "Reading Is My Cardio"],
    "gaming": ["Pause Mode Activated", "Level Up Daily", "Just One More Game", "Respawn And Retry", "Player Ready", "Born To Play"],
    "kadhai": ["Stitch Please", "Thread Is My Therapy", "Hand Embroidered Happiness", "Made With Love And Thread", "Needle And Thread Club", "Slow Stitching Slow Living",
               "Kadhai Se Pyaar", "Every Stitch Tells A Story", "Hooked On Stitching", "Handmade Never Rushed", "Sew Much Love", "Stitch By Stitch"],
    "memes": ["Not Today Brain", "Error 404 Motivation Not Found", "Loading Personality 87%", "Low Battery Social Mode", "Me Trying My Best", "Brain Has Too Many Tabs Open",
              "Everything Is Fine", "Ctrl Alt Delete My Week", "Buffering Please Wait", "Do Not Disturb I Am Overthinking", "Running On Snacks", "Out Of Office In My Head"],
    "positive": ["Good Vibes Only", "Be Kind Always", "Stay Curious", "Small Steps Big Dreams", "Choose Joy", "Begin Again"],
}
# v24.51: endless captions from templates x niche words (the fixed banks above ran out after a few designs)
TEMPLATES = ["{w} Mode On", "Powered By {w}", "Life Is Better With {w}", "More {w} Please", "{w} Club", "Team {w}", "Obsessed With {w}", "Fueled By {w}",
             "{w} Is My Love Language", "Just Here For The {w}", "Never Enough {w}", "Say Yes To {w}", "{w} Makes Me Happy", "Daily Dose Of {w}", "Keep Calm And {w} On"]
WORDS = {"coffee": ["Coffee", "Espresso", "Latte", "Cold Brew"], "dogs": ["Dogs", "Puppies", "Paws", "Fur Babies"], "cats": ["Cats", "Kittens", "Purrs", "Whiskers"],
         "fitness": ["Gym", "Cardio", "Lifting", "Protein"], "gardening": ["Plants", "Flowers", "Gardening", "Herbs"], "teachers": ["Teaching", "Books", "Class", "Learning"],
         "travel": ["Travel", "Road Trips", "Adventure", "Sunsets"], "books": ["Books", "Reading", "Stories", "Libraries"], "gaming": ["Gaming", "Levels", "Controllers", "Pixels"],
         "positive": ["Kindness", "Joy", "Sunshine", "Hope"], "kadhai": ["Stitching", "Embroidery", "Thread", "Needles", "Handmade", "Cross Stitch"],
         "memes": ["Overthinking", "Naps", "Snacks", "Monday", "Wifi", "Deadlines"]}


ADJ = ["Happy", "Lazy", "Wild", "Sleepy", "Tiny", "Mighty", "Cozy", "Proud", "Silly", "Brave", "Calm", "Sassy", "Little", "Lucky", "Dreamy"]
TEMPLATES2 = ["{a} {w} Energy", "{a} {w} Club", "{a} {w} Forever", "Certified {a} {w} Lover"]


def combo_slogans(niche: str) -> list[str]:
    words = WORDS.get(niche.lower()) or [niche.title()]
    out = [t.format(w=w) for w in words for t in TEMPLATES] + [t.format(a=a, w=w) for w in words for a in ADJ for t in TEMPLATES2]
    random.Random(sum(map(ord, niche))).shuffle(out)
    return out


# things that must never go on a product (trademarks, characters, famous people): the whole phrase is dropped if any matches
BLOCKED = re.compile(r"\b(nike|adidas|puma|disney|marvel|dc comics|batman|superman|spiderman|pokemon|nintendo|mario|zelda|minecraft|fortnite|roblox|barbie|hello kitty|"
                     r"harry potter|hogwarts|star wars|jedi|yoda|mickey|minnie|frozen|elsa|peppa|paw patrol|coca.?cola|pepsi|starbucks|gucci|louis vuitton|chanel|supreme|"
                     r"apple|iphone|google|amazon|netflix|youtube|tiktok|instagram|facebook|meta|tesla|lego|nfl|nba|fifa|olympics|trump|biden|modi|taylor swift|beyonce|"
                     r"messi|ronaldo|kohli|elon|bts|blackpink|one piece|naruto|goku|dragon ball|squid game|barca|real madrid|ipl|csk|rcb)\b", re.I)
FONTS = ["C:/Windows/Fonts/impact.ttf", "C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/google-fonts/Poppins-Bold.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/Library/Fonts/Arial Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"]


_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "$": "s", "@": "a", "!": "i"})
# long, unmistakable names: also caught when written with spaces or symbols in between ("p o k e m o n", "n1k3")
_SQUASHED = ("pokemon", "nintendo", "minecraft", "fortnite", "spiderman", "batman", "superman", "starbucks", "disney", "marvel", "barbie", "hogwarts", "mickey", "peppa",
             "netflix", "tiktok", "instagram", "facebook", "gucci", "chanel", "blackpink", "naruto", "adidas", "louisvuitton", "harrypotter", "starwars", "hellokitty", "cocacola")


def safe_text(t: str) -> bool:
    t = (t or "").strip()
    if not (3 <= len(t) <= 60) or BLOCKED.search(t) or not re.fullmatch(r"[A-Za-z0-9 '!?,.&:%\-]+", t):
        return False
    low = t.lower().translate(_LEET)  # v24.54: leet-speak and spaced-out spellings of a protected name
    if BLOCKED.search(low):
        return False
    squashed = re.sub(r"[^a-z]", "", low)
    return not any(w in squashed for w in _SQUASHED)


def clean_text(t: str) -> str:
    return re.sub(r"\s+", " ", str(t).strip().strip('"\'`.').replace("\u2019", "'"))[:60]


def _font(size: int) -> ImageFont.FreeTypeFont:
    for f in FONTS:
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            continue
    return ImageFont.load_default(size)  # Pillow >= 10.1 ships a scalable font, so this still works on a bare machine


def _wrap(text: str) -> list[str]:
    words = text.split()
    if len(words) <= 1:
        return words or [text]
    best = [" ".join(words)]
    n = 3 if len(words) >= 5 else 2 if len(words) >= 2 else 1
    per = -(-len(words) // n)  # ceil
    lines = [" ".join(words[i:i + per]) for i in range(0, len(words), per)]
    return lines if lines else best


def _fit(draw: ImageDraw.ImageDraw, line: str, maxw: int, cap: int, stroke_ratio: float = 0.06) -> tuple[ImageFont.FreeTypeFont, int, tuple[int, int, int, int]]:
    lo, hi = 40, cap
    while lo < hi:  # biggest size whose width fits
        mid = (lo + hi + 1) // 2
        f = _font(mid)
        box = draw.textbbox((0, 0), line, font=f, stroke_width=max(2, int(mid * stroke_ratio)))
        if box[2] - box[0] <= maxw:
            lo = mid
        else:
            hi = mid - 1
    f = _font(lo)
    sw = max(2, int(lo * stroke_ratio))
    return f, sw, draw.textbbox((0, 0), line, font=f, stroke_width=sw)


def render(text: str, style: str = "stack", palette: str = "sunrise") -> bytes:
    main, accent, outline = PALETTES.get(palette, PALETTES["sunrise"])
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lines = _wrap(text.upper())
    maxw = int(W * (0.62 if style == "badge" else 0.88))
    cap = 760 if style != "badge" else 520
    fitted = [_fit(d, ln, maxw, cap) for ln in lines]
    gap = 70
    total = sum(b[3] - b[1] for _, _, b in fitted) + gap * (len(fitted) - 1)
    y = (H - total) // 2
    if style == "badge":
        r = 1350
        d.ellipse((W // 2 - r, H // 2 - r, W // 2 + r, H // 2 + r), outline=accent, width=70)
        d.ellipse((W // 2 - r + 150, H // 2 - r + 150, W // 2 + r - 150, H // 2 + r - 150), outline=outline, width=24)
    if style == "retro":
        band = total + 360
        top = y - 180
        for i, c in enumerate((accent, main, accent)):
            d.rectangle((0, top + i * band // 3, W, top + (i + 1) * band // 3), fill=c)
    for i, (ln, (f, sw, box)) in enumerate(zip(lines, fitted)):
        w, h = box[2] - box[0], box[3] - box[1]
        color = main if (i % 2 == 0 or style == "retro") else accent
        if style == "retro":
            color = "#FFFFFF"
        d.text(((W - w) // 2 - box[0], y - box[1]), ln, font=f, fill=color, stroke_width=sw, stroke_fill=outline)
        y += h + gap
    if style == "underline":
        bar_y = y + 10
        d.rounded_rectangle((W // 2 - 700, bar_y, W // 2 + 700, bar_y + 90), radius=45, fill=accent, outline=outline, width=12)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def ai_slogans(db: Session, niche: str, n: int) -> list[str]:
    from . import assistant
    if not assistant.configured(db):
        return []
    try:
        c = assistant.config(db)
        raw = assistant.call_model(c, "You write short, original t-shirt slogans. Reply ONLY with a JSON list of strings.", [],
                                   f"Write {n} original slogans (2 to 6 words each, no punctuation tricks) for the niche '{niche}'. Never use brand names, characters, celebrities, "
                                   f"song or movie lines, or known catchphrases. Plain English letters only.")
        m = re.search(r"\[.*\]", raw, re.S)
        return [clean_text(x) for x in json.loads(m.group(0)) if isinstance(x, str)] if m else []
    except Exception as e:  # the bank still works
        log.warning("ai slogans failed: %s", e)
        return []


def slogans(db: Session, niche: str, n: int = 3) -> list[tuple[str, str]]:
    """[(text, source)] that are safe and not already designed."""
    have = {r[0].lower() for r in db.query(Design.text).all()}
    out: list[tuple[str, str]] = []
    for src, items in (("ai", ai_slogans(db, niche, n + 3)), ("builtin", NICHES.get(niche.lower(), [t for v in NICHES.values() for t in v])), ("combo", combo_slogans(niche))):
        for t in items:
            t = clean_text(t)
            if safe_text(t) and t.lower() not in have and t.lower() not in {x[0].lower() for x in out}:
                out.append((t, src))
            if len(out) >= n:
                return out
    return out


def make_design(db: Session, niche: str, text: str, source: str = "builtin", style: Optional[str] = None, palette: Optional[str] = None,
                art: Optional[bool] = None, ptype: Optional[str] = None) -> Design:
    """art=None: AI picture when it is switched on and under the daily cap, otherwise lettering. art=False: lettering only. art=True: same as None (never forces a paid call when off)."""
    text = clean_text(text)
    if not safe_text(text):
        raise ValueError("Ye text design ke liye surakshit nahi hai (brand/character/celebrity naam ya galat akshar).")
    n = db.query(Design).count()
    seen = _looks_on(db, ptype) if ptype else set()
    if (style not in STYLES or palette not in PALETTES) and ptype:
        # v24.61: a look (lettering style + colours) not yet used on THIS product; the old n % 4 / n*5 % 6 rule cycled a handful of looks per product
        combos = [(s, c) for s in STYLES for c in PALETTES]
        k = n % len(combos)
        combos = combos[k:] + combos[:k]
        fresh = next((x for x in combos if x not in seen), combos[0])
        style = style if style in STYLES else fresh[0]
        palette = palette if palette in PALETTES else fresh[1]
    style = style if style in STYLES else STYLES[n % len(STYLES)]
    pal = palette if palette in PALETTES else list(PALETTES)[(n * 5 + len(text)) % len(PALETTES)]
    png = None
    if art is not False:
        from . import art as _art
        png = _art.try_art(db, niche, text)
        if png is not None:
            source, style, pal = "ai-art", "art", ""
    if png is None and art is not False:
        m = _motif(db, niche, n, ptype)
        if m:
            png, style, pal, source = _render_motif(m, text), m[3], m[2], "motif"
    if png is None:
        png = render(text, style, pal)
    d = Design(token=secrets.token_hex(12), niche=niche[:80], text=text, style=style, palette=pal, width=W, height=H, png=png, source=source)
    db.add(d)
    db.flush()
    return d


def _looks_on(db: Session, ptype: Optional[str]) -> set:
    """(style, palette) of every design already made for this product type."""
    from ..models import PodItem
    if not ptype:
        return set()
    return {(r[0], r[1]) for r in db.query(Design.style, Design.palette).join(PodItem, PodItem.design_id == Design.id).filter(PodItem.ptype == ptype).distinct().all()}


def png_of(d: Design) -> bytes:
    """The design's picture. Old designs may have had their stored bytes dropped by the POD care agent (database space); lettering and motif designs are drawn
    again from their own text/style/palette (same result), AI art cannot be and is never dropped."""
    if d.png:
        return d.png
    if d.source == "motif":
        from . import pod_art as PA
        form, hoop = PA.parse_key(d.style)
        return PA.render(form, hoop, d.palette, d.text)
    return render(d.text, d.style, d.palette)


MOTIF_NICHES = {"kadhai": ("cs", "phulkari", "kantha", "mandala", "paisley", "wreath", "sampler", "sprig"), "memes": ("mascot", "reaction")}


def _motif(db: Session, niche: str, n: int, ptype: Optional[str] = None):
    """-> (form, hoop, palette, stored_style) when this design should be a motif (embroidery / original mascot) design, else None.
    kadhai and memes niches always are; other niches get one motif design in three (setting pod_motifs=false stops it)."""
    from . import pod_art as PA
    fam = MOTIF_NICHES.get(niche.lower())
    if S.get(db, "pod_motifs", "") in ("0", "false"):
        return None
    if fam is None and (n % 4 == 3 if ptype else n % 3 != 2):  # one in three is a motif (v24.51); a design made for one chosen product (v24.52) is a motif 3 times in 4
        return None
    used = {(r[0], r[1]) for r in db.query(Design.style, Design.palette).filter(Design.source == "motif").all()}
    if ptype:
        used |= _looks_on(db, ptype)  # v24.61: a design is "used up" per product type too
    got = PA.pick(used, n, fam, ptype)
    if not got:
        return None
    form, hoop, pal = got
    return form, hoop, pal, PA.key_of(form, hoop, pal)[0]


def _render_motif(m, text: str) -> bytes:
    from . import pod_art as PA
    return PA.render(m[0], m[1], m[2], text)


def _types(db: Session) -> list[str]:
    """v24.70: every product type is ticked by default - a blank/missing setting means ALL types (a type is left out only when the owner ticks a subset)."""
    from .pod_publish import PRODUCT_TYPES
    raw = [x.strip() for x in S.get(db, "pod_types", "").split(",") if x.strip()]
    got = [x for x in raw if x in PRODUCT_TYPES]
    return got or list(PRODUCT_TYPES)


def config(db: Session) -> dict:
    """v24.24: "Niches" ko khali chhodna ab ek asli, supported zero-input mode hai - pehle khali save karne par
    sirf "positive" ek hi niche par atak jaata tha (kws or ["positive"]), ye apne aap mein ek bug tha. Ab khali ho
    to sabhi built-in niches use hote hain, taaki (a) agent khud rotate karke sab try kare, aur (b) Trending niche
    (trends.trending_niche) ko YouTube ke category-to-niche map mein se koi bhi niche chunne ki poori azaadi mile -
    pehle wo sirf tumhari haath se typed list mein se hi chun sakta tha."""
    kws = [x.strip().lower() for x in S.get(db, "pod_niches", "").split(",") if x.strip()]
    return {"niches": kws or sorted(NICHES), "types": _types(db),
            "daily": max(1, min(30, int(S.get(db, "pod_daily", "4") or 4))), "batch": max(1, min(5, int(S.get(db, "pod_batch", "2") or 2))),
            "markup": S.get_decimal(db, "pod_markup") if S.get(db, "pod_markup", "") else __import__("decimal").Decimal("2.2")}
