"""POD motif art (v24.51): original designs drawn by code (Pillow). No photos, no copies of anyone's pictures, no known characters.

Two families, both made from scratch:
  * KADHAI / embroidery looks: cross-stitch sprites, phulkari-style darning diamonds, kantha running-stitch panels, zari mandalas, paisley (boota) rosettes,
    floral wreaths, stitched sampler borders, chikankari-style sprigs. Each can sit inside an embroidery hoop.
  * Meme-STYLE original mascots (bean, cloud, cup, cactus, mushroom, toast, moon, egg, drop, star, blob, ghost) with a mood face and a small accessory, plus
    text-only "reaction" layouts (error box, loading bar, low battery, sticky note, speech bubble). The mascots are invented here: they are NOT meant to look like
    any existing character, and real meme photos are never used (they belong to someone else and get stores shut down).

A "form" is one shape (family + variant); a design is form x thread palette. `space()` counts both. `pick()` walks the space in a scrambled order and never repeats a
(form, palette) pair that is already stored. The master PNG is 3000x3600 transparent; `for_product()` re-fits it to each product's print shape and `mockup()` draws a simple
product picture around it (a plain drawing, not a photo)."""
from __future__ import annotations

import io
import os
import re
import threading
import math
import random
from typing import Optional

from PIL import Image, ImageDraw

from . import pod_designer as D

W, H = D.W, D.H
CX, CY = W // 2, H // 2 - 120

# four thread colours + a dark outline: dark outline keeps the art readable on white AND black products
PALETTES = {
    "indigo_gold": ["#2F4B9B", "#F2B632", "#F7F1E3", "#D1495B", "#14162B"],
    "madder_red": ["#C8263A", "#F5E6C8", "#2B4C7E", "#E9A23B", "#1E1215"],
    "peacock": ["#0E8F8A", "#2E5BBA", "#F4C430", "#E8505B", "#0B1B2B"],
    "saffron": ["#FF9F1C", "#E4572E", "#FFE8B0", "#6A4C93", "#2A1708"],
    "rose_garden": ["#E56B8F", "#F7B2C4", "#6BAA75", "#FFF1E6", "#3A1620"],
    "forest": ["#2D6A4F", "#95D5B2", "#F2CC8F", "#E07A5F", "#0F2318"],
    "snow": ["#FFFFFF", "#CFE8FF", "#F9D5E5", "#FFF3B0", "#1A1A2E"],
    "pastel": ["#B8C0FF", "#FFC8DD", "#BDE0FE", "#CAFFBF", "#2B2D42"],
    "sunset": ["#FF5D8F", "#FF9E00", "#FFD60A", "#7B2CBF", "#220F2E"],
    "ocean": ["#00B4D8", "#90E0EF", "#FFFFFF", "#F77F00", "#03045E"],
    "berry_mint": ["#B5179E", "#7209B7", "#80FFDB", "#F8F9FA", "#1B0B2E"],
    "coral": ["#FF6B6B", "#FFD166", "#06D6A0", "#F8F9FA", "#26282B"],
}
PAL = list(PALETTES)
IMG_REF: list = [None]  # the image being drawn (the sticky note is pasted onto it)

ICONS = {
    "heart": ["000000000", "011000110", "111101111", "111111111", "111111111", "011111110", "001111100", "000111000", "000010000"],
    "flower": ["000010000", "001111100", "011121110", "011222110", "111222111", "011222110", "011121110", "001111100", "000010000"],
    "mushroom": ["000111000", "011111110", "111121111", "111111211", "111111111", "001111100", "000333000", "000333000", "000333000"],
    "cactus": ["000030000", "030030300", "030033300", "033033000", "003333000", "000333000", "000333000", "000333000", "002222200"],
}
SPRITES = 600           # seeded symmetric pixel sprites (each its own little creature/charm)
MASCOT_BODIES = ["bean", "cloud", "cup", "cactus", "mushroom", "toast", "moon", "egg", "drop", "star", "blob", "ghost"]
MOODS = ["happy", "tired", "angry", "cool", "cry", "shock", "sleepy", "smug", "dead", "love"]
ACCS = ["none", "party", "phones", "blush", "bow"]
LAYOUTS = ["error", "loading", "battery", "sticky", "speech"]


def _forms() -> list[str]:
    f = [f"cs:{n}" for n in list(ICONS) + [str(i) for i in range(SPRITES)]]
    f += [f"phulkari:{s}:{r}" for s in ("diamond", "octagon", "square") for r in (3, 4, 5, 6)]
    f += [f"kantha:{s}:{a}" for s in ("circle", "round", "arch") for a in (0, 1, 2)]
    f += [f"mandala:{p}:{r}" for p in (8, 10, 12, 16, 20) for r in (3, 4, 5)]
    f += [f"paisley:{m}:{n}" for m in ("single", "pair", "rosette") for n in (1, 2, 3)]
    f += [f"wreath:{lv}:{fl}" for lv in (10, 14, 18, 22) for fl in (3, 5, 7, 9)]
    f += [f"sampler:{b}" for b in ("zigzag", "diamonds", "triangles", "crosses", "dashes", "hearts")]
    f += [f"sprig:{b}" for b in (3, 4, 5, 6)]
    f += [f"mascot:{b}:{m}:{a}" for b in MASCOT_BODIES for m in MOODS for a in ACCS]
    f += [f"reaction:{x}" for x in LAYOUTS]
    # ---- v24.52: appended AFTER the old ones (stored styles are indexes into this list, so the order above must never change)
    f += [f"m3:{b}:{m}:{a}" for b in MASCOT_BODIES for m in MOODS for a in ACCS]
    f += [f"an3:{k}:{m}:{a}" for k in ANIMALS for m in MOODS for a in ACCS]
    f += [f"inf:{s}:{a}" for s in SHAPES for a in ("single", "trio", "scatter", "stack")]
    f += [f"puffy:{c}" for c in range(4)] + [f"puffy:{c}:b" for c in range(4)]
    f += [f"extr:{c}:{d}" for c in range(4) for d in range(4)]
    f += [f"grunge:{c}" for c in range(4)]
    f += [f"marble:{s}:{n}" for s in SHAPES for n in range(8)]
    f += [f"tiedye:{s}:{n}" for s in SHAPES for n in range(3, 9)]
    f += [f"wcolor:{s}:{n}" for s in SHAPES for n in range(8)]
    f += [f"halftone:{s}:{m}:{d}" for s in SHAPES for m in ("radial", "linear", "diag") for d in "012"]
    f += [f"topo:{s}:{n}" for s in SHAPES for n in range(8)]
    f += [f"sunset:{n}" for n in range(6)]
    f += [f"terrazzo:{s}:{n}" for s in SHAPES for n in range(6)]
    f += [f"neon:{s}:{n}" for s in SHAPES for n in (2, 3, 4)]
    f += [f"papercut:{s}:{n}:{k}" for s in SHAPES for n in (3, 4, 5) for k in range(4)]
    return f


# the 3D / texture shapes live in pod_art3d (it imports this module, so the lists are repeated here)
SHAPES = ["circle", "heart", "star", "hex", "blob", "round", "arch", "drop", "cloud", "flower", "moon", "diamond"]
ANIMALS = ["bear", "cat", "bunny", "panda", "frog", "owl", "pig", "chick"]
EMBROIDERY = ("cs", "phulkari", "kantha", "mandala", "paisley", "wreath", "sampler", "sprig")
ART3D = ("m3", "an3", "inf", "puffy", "extr", "grunge", "marble", "tiedye", "wcolor", "halftone", "topo", "sunset", "terrazzo", "neon", "papercut")
SOFT = ("marble", "tiedye", "wcolor", "topo", "sunset", "papercut", "terrazzo", "neon")
TEXTY = ("puffy", "extr", "grunge", "sampler", "reaction")
_ALL = EMBROIDERY + ("mascot", "reaction") + ART3D
# Which looks suit which product. Hand embroidery belongs on cloth and paper things, never on a mug, a bottle, a phone case or a mouse pad.
FITS = {
    "tshirt": _ALL, "hoodie": _ALL, "tote": _ALL,
    "poster": _ALL, "sticker": tuple(x for x in _ALL if x not in ("sampler", "grunge")),
    "mug": ("mascot", "reaction", "puffy", "extr", "m3", "an3", "inf", "marble", "tiedye", "wcolor", "halftone", "topo", "sunset", "terrazzo", "neon", "papercut"),
    "bottle": ("mascot", "m3", "an3", "inf", "marble", "tiedye", "halftone", "topo", "sunset", "terrazzo", "neon", "papercut", "extr"),
    "phone_case": ("mascot", "m3", "an3", "inf", "marble", "tiedye", "wcolor", "halftone", "topo", "sunset", "terrazzo", "neon", "papercut"),
    **{k: _ALL for k in ("canvas", "framed_poster", "wallpaper", "tapestry", "blanket", "pillow", "shower_curtain", "towel", "puzzle", "notebook", "apron", "desk_mat")},
    **{k: ("mascot", "m3", "an3", "inf", "marble", "tiedye", "wcolor", "halftone", "topo", "sunset", "terrazzo", "neon", "papercut", "extr") for k in ("cap", "clock", "coaster")},
    "mousepad": ("mascot", "reaction", "m3", "an3", "inf", "marble", "tiedye", "wcolor", "halftone", "topo", "sunset", "terrazzo", "neon", "papercut", "extr", "puffy"),
}


def families_for(ptype: Optional[str]) -> Optional[tuple[str, ...]]:
    return FITS.get(ptype or "")


FORMS = _forms()
HOOPABLE = ("cs:", "wreath:", "mandala:", "sprig:", "paisley:")


def space() -> dict:
    """How many different designs can be made. forms = distinct shapes (hoop on/off counted for the ones that can have a hoop); designs = shapes x thread palettes."""
    hoop = sum(1 for f in FORMS if f.startswith(HOOPABLE))
    forms = len(FORMS) + hoop
    return {"forms": forms, "palettes": len(PAL), "designs": forms * len(PAL)}


_IDX = {f: i for i, f in enumerate(FORMS)}


def key_of(form: str, hoop: bool, pal: str) -> tuple[str, str]:
    """What is stored on the Design row (style, palette): the form's number in FORMS (+ 'h' for the hoop) and the palette name."""
    return f"f{_IDX[form]}{'h' if hoop else ''}", pal


def parse_key(style: str) -> Optional[tuple[str, bool]]:
    m = style[1:].rstrip("h") if style.startswith("f") else ""
    return (FORMS[int(m)], style.endswith("h")) if m.isdigit() and int(m) < len(FORMS) else None


_NP: Optional[bool] = None
HEAVY = threading.Lock()  # v24.56: only ONE big picture (3D art, product mockup) is drawn at a time; several at once blew Render's 512 MB limit
HEAVY_FAMILIES = ("wcolor", "marble", "papercut", "halftone", "tiedye", "m3", "an3", "inf", "puffy", "extr", "topo", "sunset", "terrazzo")  # measured 110-225 MB each; neon and grunge are light


def _limit_mb() -> int:
    """The memory this server may use: POD_MEM_MB, else the container limit, else 512 on Render, else unknown (0)."""
    try:
        if os.environ.get("POD_MEM_MB"):
            return int(os.environ["POD_MEM_MB"])
        for f in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
            try:
                v = open(f).read().strip()
                if v.isdigit() and int(v) < 1 << 40:
                    return int(v) // (1 << 20)
            except OSError:
                pass
    except ValueError:
        pass
    return 512 if os.environ.get("RENDER") else 0


def _rss_mb() -> int:
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def headroom_ok(need_mb: int = 280) -> bool:
    """False when this server is short of memory for a big picture right now (then the heavy 3D families are not picked)."""
    lim = _limit_mb()
    return True if not lim else lim - _rss_mb() >= need_mb


def trim_memory() -> None:
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)  # give freed memory back to the system (Python keeps it otherwise)
    except Exception:
        pass


def numpy_ok() -> bool:
    """True when numpy can be imported (the 3D art needs it). Checked once."""
    global _NP
    if _NP is None:
        try:
            import numpy  # noqa: F401
            _NP = True
        except Exception:
            _NP = False
    return _NP


def pick(used: set[tuple[str, str]], n: int, families: Optional[tuple[str, ...]] = None, ptype: Optional[str] = None) -> Optional[tuple[str, bool, str]]:
    """Next unused (form, hoop, palette) for design number n; walks the whole space in a scrambled order so neighbours never look alike. None when it is all used."""
    fit = FITS.get(ptype or "")
    if fit:
        families = (tuple(x for x in families if x in fit) or fit) if families else fit  # a niche whose looks do not suit this product (kadhai on a mug) falls back to what suits it
    pool = [(f, h) for f in FORMS if not families or f.split(":")[0] in families for h in ((False, True) if f.startswith(HOOPABLE) else (False,))]
    if not numpy_ok():  # no numpy on this machine: the 3D families cannot be drawn, never pick them (the agent keeps working with the others)
        pool = [(f, h) for f, h in pool if f.split(":")[0] not in ART3D]
    elif not headroom_ok():
        pool = [(f, h) for f, h in pool if f.split(":")[0] not in HEAVY_FAMILIES] or pool
    total = len(pool) * len(PAL)
    if not total:
        return None
    step = 7919  # prime, so a multiplicative walk visits every slot
    while math.gcd(step, total) != 1:
        step += 2
    for j in range(total):
        i = ((n + j) * step + 13) % total
        form, hoop = pool[i % len(pool)]
        pal = PAL[(i // len(pool) + (i % len(pool)) * 5) % len(PAL)]
        if key_of(form, hoop, pal) not in used:
            return form, hoop, pal
    return None


# ---------------------------------------------------------------- drawing helpers
def _ink(pal: str) -> tuple[list[str], str]:
    p = PALETTES[pal]
    return p[:4], p[4]


def _line(d, a, b, color, w):
    d.line([a, b], fill=color, width=w)
    r = w / 2
    for x, y in (a, b):
        d.ellipse((x - r, y - r, x + r, y + r), fill=color)


def _dashed(d, pts, color, w, dash=90, gap=40):
    """A running stitch along a polyline."""
    carry, on = 0.0, True
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg == 0:
            continue
        t = 0.0
        while t < seg:
            run = (dash if on else gap) - carry
            e = min(seg, t + run)
            if on:
                _line(d, (x0 + (x1 - x0) * t / seg, y0 + (y1 - y0) * t / seg), (x0 + (x1 - x0) * e / seg, y0 + (y1 - y0) * e / seg), color, w)
            carry = 0.0 if e - t >= run - 1e-6 else carry + (e - t)
            if e - t >= run - 1e-6:
                on = not on
            t = e


def _satin(d, cx, cy, rx, ry, ang, color, step=26, line_w=24, outline=None):
    """An ellipse filled with parallel satin stitches (rx along the axis at angle `ang`)."""
    ca, sa = math.cos(ang), math.sin(ang)
    u = -rx
    while u <= rx:
        v = ry * math.sqrt(max(0.0, 1 - (u / rx) ** 2))
        a = (cx + u * ca - (-v) * sa, cy + u * sa + (-v) * ca)
        b = (cx + u * ca - v * sa, cy + u * sa + v * ca)
        d.line([a, b], fill=color, width=line_w)
        u += step
    if outline:
        pts = [(cx + rx * math.cos(t) * ca - ry * math.sin(t) * sa, cy + rx * math.cos(t) * sa + ry * math.sin(t) * ca) for t in [i * math.pi / 30 for i in range(61)]]
        d.line(pts, fill=outline, width=10, joint="curve")


def _xstitch(d, x, y, s, color, w):
    h = s * 0.42
    d.line([(x - h, y - h), (x + h, y + h)], fill=color, width=w)
    d.line([(x - h, y + h), (x + h, y - h)], fill=color, width=w)


def _text(d, text, box, color, outline, cap=520):
    """Wrapped, outlined lettering fitted into box=(x0,y0,x1,y1)."""
    x0, y0, x1, y1 = box
    lines = D._wrap(text.upper())
    fit = [D._fit(d, ln, x1 - x0, cap) for ln in lines]
    total = sum(b[3] - b[1] for _, _, b in fit) + 40 * (len(fit) - 1)
    scale = min(1.0, (y1 - y0) / max(total, 1))
    if scale < 1:
        fit = [D._fit(d, ln, int((x1 - x0) * scale), int(cap * scale)) for ln in lines]
        total = sum(b[3] - b[1] for _, _, b in fit) + 40 * (len(fit) - 1)
    y = y0 + ((y1 - y0) - total) // 2
    for ln, (f, sw, b) in zip(lines, fit):
        w, h = b[2] - b[0], b[3] - b[1]
        d.text((x0 + ((x1 - x0) - w) // 2 - b[0], y - b[1]), ln, font=f, fill=color, stroke_width=sw, stroke_fill=outline)
        y += h + 40


# ---------------------------------------------------------------- kadhai families
def _sprite_grid(name: str) -> list[list[int]]:
    if name in ICONS:
        return [[int(c) for c in row] for row in ICONS[name]]
    rnd = random.Random(int(name) * 7919 + 17)
    n = 9
    g = [[0] * n for _ in range(n)]
    for _ in range(6):  # a few tries until it has a reasonable amount of fill
        g = [[0] * n for _ in range(n)]
        for y in range(n):
            for x in range(5):
                v = 1 if rnd.random() < (0.62 if 1 < y < 7 else 0.4) else 0
                g[y][x] = g[y][n - 1 - x] = v
        for y in range(n):
            g[y][4] = 1 if rnd.random() < 0.7 else 0
        if 26 <= sum(map(sum, g)) <= 52:
            break
    for x in (3, 5):  # eyes: two empty cells inside the body make it look alive
        if g[3][x]:
            g[3][x] = 4
    return g


def _cross(d, form, cols, ink):
    g = _sprite_grid(form.split(":")[1])
    n, cell = len(g), 250
    x0, y0 = CX - n * cell // 2, CY - n * cell // 2
    for y, row in enumerate(g):
        for x, v in enumerate(row):
            if not v:
                continue
            col = ink if v == 4 else cols[{1: (y * 3 // n) % 3, 2: 1, 3: 2}.get(v, 0)] if v != 1 else cols[(y * 4 // n + x // 4) % 3]
            _xstitch(d, x0 + x * cell + cell / 2, y0 + y * cell + cell / 2, cell, col, 52)


def _phulkari(d, form, cols, ink):
    _, shape, rings = form.split(":")
    rings = int(rings)
    for i in range(rings, 0, -1):
        R = 1000 * i / rings
        k = {"diamond": [(0, -R), (R, 0), (0, R), (-R, 0)], "square": [(-R, -R), (R, -R), (R, R), (-R, R)],
             "octagon": [(R * math.cos(math.pi / 8 + j * math.pi / 4), R * math.sin(math.pi / 8 + j * math.pi / 4)) for j in range(8)]}[shape]
        pts = [(CX + x, CY + y) for x, y in k] + [(CX + k[0][0], CY + k[0][1])]
        _dashed(d, pts, cols[(rings - i) % 4], 46, dash=120, gap=50)
        _dashed(d, [(x + 40, y + 40) for x, y in pts], cols[(rings - i + 2) % 4], 30, dash=60, gap=60)
    d.ellipse((CX - 90, CY - 90, CX + 90, CY + 90), fill=cols[1], outline=ink, width=14)


def _kantha(d, form, cols, ink):
    _, shape, amp = form.split(":")
    a = (30, 55, 90)[int(amp)]

    def inside(x, y):
        if shape == "circle":
            return (x - CX) ** 2 + (y - CY) ** 2 < 1200 ** 2
        if shape == "round":
            return abs(x - CX) < 1150 and abs(y - CY) < 1150 and (abs(x - CX) < 800 or abs(y - CY) < 800 or (abs(x - CX) - 800) ** 2 + (abs(y - CY) - 800) ** 2 < 350 ** 2)
        return abs(x - CX) < 1050 and (y - CY) > -1250 and ((y - CY) < 1050) and not (y - CY < -700 and (x - CX) ** 2 + (y - CY + 700) ** 2 > 1050 ** 2)
    row = 0
    for y in range(CY - 1250, CY + 1250, 78):
        pts = [(x, y + a * math.sin(x / 140.0 + row)) for x in range(CX - 1250, CX + 1250, 20)]
        seg = []
        for p in pts + [(None, None)]:
            if p[0] is not None and inside(*p):
                seg.append(p)
            elif seg:
                _dashed(d, seg, cols[row % 3], 30, dash=110, gap=44)
                seg = []
        row += 1
    r = 330
    d.ellipse((CX - r, CY - r, CX + r, CY + r), fill=ink)
    for k in range(8):
        t = k * math.pi / 4
        _satin(d, CX + 190 * math.cos(t), CY + 190 * math.sin(t), 150, 70, t, cols[k % 2 + 1], 22, 20)
    d.ellipse((CX - 70, CY - 70, CX + 70, CY + 70), fill=cols[3])


def _mandala(d, form, cols, ink):
    _, petals, rings = form.split(":")
    petals, rings = int(petals), int(rings)
    for k in range(rings, 0, -1):
        R = 1050 * k / rings
        ry = max(34, 3.14159 * R / petals * 0.62)
        for j in range(petals):
            t = 2 * math.pi * j / petals + (math.pi / petals if k % 2 else 0)
            _satin(d, CX + (R - ry) * math.cos(t), CY + (R - ry) * math.sin(t), ry * 1.6, ry * 0.8, t, cols[(k + j % 2) % 4], 20, 20, outline=ink)
    d.ellipse((CX - 110, CY - 110, CX + 110, CY + 110), fill=cols[1], outline=ink, width=16)
    for j in range(petals * 2):
        t = j * math.pi / petals
        x, y = CX + 1190 * math.cos(t), CY + 1190 * math.sin(t)
        d.ellipse((x - 26, y - 26, x + 26, y + 26), fill=cols[(j) % 4])


def _paisley_pts(scale, bend):
    out = []
    for i in range(0, 61):
        t = i * math.pi * 2 / 60
        x = math.sin(t) * math.sin(t / 2) ** 1.2
        y = -math.cos(t)
        out.append((scale * (x * 0.62 + bend * y * y * 0.35), scale * y * 0.95))
    return out


def _one_paisley(d, cx, cy, size, ang, cols, ink):
    ca, sa = math.cos(ang), math.sin(ang)
    for s in (1.0, 0.86, 0.72, 0.58, 0.44, 0.3):
        pts = [(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in _paisley_pts(size * s, 0.9)]
        _dashed(d, pts + pts[:1], ink if s == 1.0 else cols[int(s * 10) % 4], 30 if s != 1.0 else 38, dash=84, gap=34)
    d.ellipse((cx - size * 0.07, cy - size * 0.07, cx + size * 0.07, cy + size * 0.07), fill=cols[1], outline=ink, width=10)


def _paisley(d, form, cols, ink):
    _, mode, n = form.split(":")
    n = int(n)
    if mode == "single":
        _one_paisley(d, CX, CY, 1100 + n * 120, -0.5 + n * 0.3, cols, ink)
    elif mode == "pair":
        _one_paisley(d, CX - 420, CY, 760 + n * 60, -0.4, cols, ink)
        _one_paisley(d, CX + 420, CY, 760 + n * 60, math.pi + 0.4, cols, ink)
    else:
        k = 4 + n
        for j in range(k):
            t = 2 * math.pi * j / k
            _one_paisley(d, CX + 500 * math.cos(t), CY + 500 * math.sin(t), 620, t + math.pi / 2, cols, ink)
        d.ellipse((CX - 120, CY - 120, CX + 120, CY + 120), fill=cols[2], outline=ink, width=14)


def _flower(d, x, y, r, cols, ink, petals=5):
    for j in range(petals):
        t = 2 * math.pi * j / petals
        _satin(d, x + r * 0.55 * math.cos(t), y + r * 0.55 * math.sin(t), r * 0.55, r * 0.34, t, cols[j % 2], 16, 16, outline=ink)
    d.ellipse((x - r * 0.2, y - r * 0.2, x + r * 0.2, y + r * 0.2), fill=cols[1], outline=ink, width=8)


def _wreath(d, form, cols, ink):
    _, lv, fl = form.split(":")
    lv, fl = int(lv), int(fl)
    R = 880
    for j in range(lv):
        t = 2 * math.pi * j / lv
        _satin(d, CX + R * math.cos(t), CY + R * math.sin(t), 190, 70, t + math.pi / 2 + 0.5, cols[2 if j % 2 else 1], 20, 18, outline=ink)
    for j in range(fl):
        t = 2 * math.pi * (j + 0.5) / fl
        _flower(d, CX + R * math.cos(t), CY + R * math.sin(t), 260, [cols[0], cols[3]], ink)


def _sampler(d, form, cols, ink, text):
    b = form.split(":")[1]
    cell = 110
    x0, y0, x1, y1 = CX - 1200, CY - 1500, CX + 1200, CY + 1500
    d.rectangle((x0 - 30, y0 - 30, x1 + 30, y1 + 30), outline=ink, width=14)
    nx, ny = (x1 - x0) // cell, (y1 - y0) // cell
    for ring in range(2):
        for i in range(nx + 1):
            for j in (0, ny):
                x, y = x0 + i * cell, y0 + j * cell + (cell * (1.5 if j == 0 else -1.5)) * ring + (cell * 1.2 if j == 0 else -cell * 1.2)
                _cell(d, b, x, y, i, cell, cols[(i + ring) % 4])
        for j in range(ny + 1):
            for i in (0, nx):
                x, y = x0 + i * cell + (cell * 1.2 if i == 0 else -cell * 1.2) + (cell * (1.5 if i == 0 else -1.5)) * ring, y0 + j * cell
                _cell(d, b, x, y, j, cell, cols[(j + ring) % 4])
    if text:
        _text(d, text, (x0 + 300, y0 + 500, x1 - 300, y1 - 500), cols[1], ink, 480)
    else:
        _flower(d, CX, CY, 900, [cols[0], cols[1]], ink, 8)


def _cell(d, b, x, y, i, s, col):
    h = s * 0.36
    if b == "zigzag":
        d.line([(x - h, y + (h if i % 2 else -h)), (x + h, y + (-h if i % 2 else h))], fill=col, width=30)
    elif b == "diamonds":
        d.polygon([(x, y - h), (x + h, y), (x, y + h), (x - h, y)], outline=col, width=22)
    elif b == "triangles":
        d.polygon([(x - h, y + h), (x + h, y + h), (x, y - h)] if i % 2 else [(x - h, y - h), (x + h, y - h), (x, y + h)], fill=col)
    elif b == "crosses":
        _xstitch(d, x, y, s * 1.2, col, 30)
    elif b == "dashes":
        d.line([(x - h, y), (x + h, y)], fill=col, width=30)
    else:
        d.ellipse((x - h * 0.55, y - h * 0.9, x, y - h * 0.1), fill=col)
        d.ellipse((x, y - h * 0.9, x + h * 0.55, y - h * 0.1), fill=col)
        d.polygon([(x - h * 0.55, y - h * 0.35), (x + h * 0.55, y - h * 0.35), (x, y + h * 0.7)], fill=col)


def _sprig(d, form, cols, ink):
    n = int(form.split(":")[1])
    pts = [(CX + 300 * math.sin(i / 7.0), CY + 950 - i * 1800 / 40) for i in range(41)]
    d.line(pts, fill=cols[1], width=34, joint="curve")
    for k in range(n):
        y = CY + 650 - k * 1300 / n
        x = CX + 300 * math.sin((CY + 950 - y) * 40 / 1800 / 7.0)
        for side in (-1, 1):
            _satin(d, x + side * 230, y - 70, 250, 78, side * -0.45, cols[(k + (side > 0)) % 3 + 1 if False else (k % 2) + 1], 18, 18, outline=ink)
    _flower(d, pts[-1][0], pts[-1][1] - 60, 440, [cols[0], cols[2]], ink, 6)


# ---------------------------------------------------------------- original mascots (meme-style) + text layouts
def _body(d, kind, cols, ink):
    f, o, ow = cols[0], ink, 48
    x0, y0, x1, y1 = CX - 760, CY - 800, CX + 760, CY + 800
    if kind == "bean":
        d.rounded_rectangle((CX - 600, y0, CX + 600, y1), radius=600, fill=f, outline=o, width=ow)
    elif kind == "cloud":
        for (cx, cy, r) in ((CX - 450, CY + 100, 420), (CX, CY - 150, 560), (CX + 470, CY + 80, 440), (CX, CY + 260, 420)):
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=f, outline=o, width=ow)
        for (cx, cy, r) in ((CX - 450, CY + 100, 380), (CX, CY - 150, 520), (CX + 470, CY + 80, 400), (CX, CY + 260, 380)):
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=f)
    elif kind == "cup":
        d.polygon([(CX - 700, y0 + 200), (CX + 700, y0 + 200), (CX + 520, y1), (CX - 520, y1)], fill=f, outline=o, width=ow)
        d.arc((CX + 480, CY - 380, CX + 1100, CY + 280), -90, 90, fill=o, width=110)
        for dx in (-250, 0, 250):
            _dashed(d, [(CX + dx, y0 + 120 - k * 25 + 40 * math.sin(k)) for k in range(7)], cols[2], 34, 200, 0)
    elif kind == "cactus":
        d.rounded_rectangle((CX - 380, y0, CX + 380, y1), radius=380, fill=f, outline=o, width=ow)
        d.rounded_rectangle((CX - 800, CY - 350, CX - 330, CY - 80), radius=130, fill=f, outline=o, width=ow)
        d.rounded_rectangle((CX + 330, CY - 200, CX + 800, CY + 70), radius=130, fill=f, outline=o, width=ow)
    elif kind == "mushroom":
        d.rounded_rectangle((CX - 330, CY, CX + 330, y1), radius=120, fill=cols[2], outline=o, width=ow)
        d.pieslice((CX - 900, y0 - 100, CX + 900, CY + 420), 180, 360, fill=f, outline=o, width=ow)
        for (dx, dy, r) in ((-420, 0, 110), (180, -280, 140), (480, -20, 90)):
            d.ellipse((CX + dx - r, CY + dy - r - 190, CX + dx + r, CY + dy + r - 190), fill=cols[2])
    elif kind == "toast":
        d.rounded_rectangle((CX - 720, CY - 560, CX + 720, y1), radius=170, fill=cols[1], outline=o, width=ow)
        d.rounded_rectangle((CX - 590, CY - 440, CX + 590, y1 - 130), radius=120, fill=f)
        for dx in (-460, 0, 460):
            d.ellipse((CX + dx - 330, CY - 740, CX + dx + 330, CY - 200), fill=cols[1], outline=o, width=ow)
        d.rounded_rectangle((CX - 590, CY - 440, CX + 590, y1 - 130), radius=120, fill=f)
    elif kind == "moon":
        d.ellipse((CX - 820, CY - 820, CX + 820, CY + 820), fill=f, outline=o, width=ow)
        for (dx, dy, r) in ((-420, -420, 110), (440, 380, 140), (480, -300, 70)):
            d.ellipse((CX + dx - r, CY + dy - r, CX + dx + r, CY + dy + r), fill=cols[2], outline=o, width=18)
    elif kind == "egg":
        pts = [(CX + 640 * math.sin(t) * (1 - 0.18 * math.cos(t)), CY - 820 * math.cos(t) + 40) for t in [i * math.pi * 2 / 80 for i in range(81)]]
        d.polygon(pts, fill=f, outline=o, width=ow)
    elif kind == "drop":
        pts = [(CX + 760 * math.sin(t) * math.sin(t / 2) ** 1.0, CY - 800 * math.cos(t) + 40) for t in [i * math.pi * 2 / 80 for i in range(81)]]
        d.polygon(pts, fill=f, outline=o, width=ow)
    elif kind == "star":
        pts = []
        for i in range(10):
            r = 900 if i % 2 == 0 else 470
            t = -math.pi / 2 + i * math.pi / 5
            pts.append((CX + r * math.cos(t), CY + 40 + r * math.sin(t)))
        d.polygon(pts, fill=f, outline=o, width=ow)
        d.line(pts + pts[:1], fill=o, width=ow, joint="curve")
    elif kind == "blob":
        rnd = random.Random(sum(map(ord, cols[0])))
        rr = [700 + rnd.randint(-120, 120) for _ in range(8)]
        pts = []
        for i in range(72):
            t = i * math.pi * 2 / 72
            k = i / 72 * 8
            a, b = int(k) % 8, (int(k) + 1) % 8
            r = rr[a] + (rr[b] - rr[a]) * (k - int(k))
            pts.append((CX + r * math.cos(t) * 1.05, CY + r * math.sin(t) * 1.1))
        d.polygon(pts, fill=f, outline=o, width=ow)
    else:  # ghost: a sheet with a wavy hem
        pts = [(CX - 650 + 1300 * i / 40, CY - 120 - 600 * math.sin(math.pi * i / 40) ** 0.5) for i in range(41)]
        hem = [(CX + 650 - 1300 * i / 12, y1 + (70 if i % 2 == 0 else -70)) for i in range(13)]
        d.polygon(pts + [(CX + 650, y1)] + hem[1:-1] + [(CX - 650, y1)], fill=f, outline=o, width=ow)


def _face(d, mood, ink, cols, dy=0):
    fx, fy = CX, CY - 120 + dy
    e = 190  # eye distance
    o = ink
    W_ = 40

    def dot(x, y, r=46):
        d.ellipse((x - r, y - r, x + r, y + r), fill=o)

    if mood == "happy":
        dot(fx - e, fy); dot(fx + e, fy)
        d.arc((fx - 170, fy + 20, fx + 170, fy + 230), 15, 165, fill=o, width=W_)
    elif mood == "tired":
        for s in (-1, 1):
            d.pieslice((fx + s * e - 70, fy - 70, fx + s * e + 70, fy + 70), 0, 180, fill=o)
            d.line([(fx + s * e - 90, fy), (fx + s * e + 90, fy)], fill=o, width=W_)
            d.arc((fx + s * e - 70, fy + 30, fx + s * e + 70, fy + 130), 20, 160, fill=o, width=18)
        d.line([(fx - 120, fy + 190), (fx + 120, fy + 190)], fill=o, width=W_)
    elif mood == "angry":
        dot(fx - e, fy + 20); dot(fx + e, fy + 20)
        d.line([(fx - e - 90, fy - 90), (fx - e + 90, fy - 20)], fill=o, width=48)
        d.line([(fx + e + 90, fy - 90), (fx + e - 90, fy - 20)], fill=o, width=48)
        d.arc((fx - 150, fy + 150, fx + 150, fy + 330), 195, 345, fill=o, width=W_)
    elif mood == "cool":
        d.rounded_rectangle((fx - e - 140, fy - 70, fx - e + 140, fy + 90), radius=50, fill=o)
        d.rounded_rectangle((fx + e - 140, fy - 70, fx + e + 140, fy + 90), radius=50, fill=o)
        d.line([(fx - 60, fy - 20), (fx + 60, fy - 20)], fill=o, width=36)
        d.arc((fx - 130, fy + 120, fx + 190, fy + 280), 10, 150, fill=o, width=W_)
    elif mood == "cry":
        dot(fx - e, fy); dot(fx + e, fy)
        for s in (-1, 1):
            d.polygon([(fx + s * e - 30, fy + 70), (fx + s * e + 30, fy + 70), (fx + s * e, fy + 210)], fill="#3DA5FF", outline=o)
        d.arc((fx - 140, fy + 180, fx + 140, fy + 330), 200, 340, fill=o, width=W_)
    elif mood == "shock":
        for s in (-1, 1):
            d.ellipse((fx + s * e - 80, fy - 90, fx + s * e + 80, fy + 70), fill="#FFFFFF", outline=o, width=26)
            dot(fx + s * e, fy - 10, 22)
        d.ellipse((fx - 60, fy + 150, fx + 60, fy + 290), fill=o)
    elif mood == "sleepy":
        for s in (-1, 1):
            d.arc((fx + s * e - 90, fy - 50, fx + s * e + 90, fy + 90), 20, 160, fill=o, width=W_)
        d.ellipse((fx - 40, fy + 150, fx + 40, fy + 230), outline=o, width=26)
        d.text((fx + 330, fy - 260), "Z z", font=D._font(190), fill=o, stroke_width=4, stroke_fill=o)
    elif mood == "smug":
        for s in (-1, 1):
            d.pieslice((fx + s * e - 70, fy - 70, fx + s * e + 70, fy + 70), 0, 180, fill=o)
        d.line([(fx - e - 100, fy - 90), (fx - e + 80, fy - 100)], fill=o, width=36)
        d.arc((fx - 60, fy + 110, fx + 260, fy + 270), 20, 150, fill=o, width=W_)
    elif mood == "dead":
        for s in (-1, 1):
            d.line([(fx + s * e - 60, fy - 60), (fx + s * e + 60, fy + 60)], fill=o, width=40)
            d.line([(fx + s * e - 60, fy + 60), (fx + s * e + 60, fy - 60)], fill=o, width=40)
        d.line([(fx - 110, fy + 190), (fx + 110, fy + 190)], fill=o, width=W_)
        d.ellipse((fx + 20, fy + 190, fx + 110, fy + 300), fill="#FF8FA3", outline=o, width=14)
    else:  # love
        for s in (-1, 1):
            x, y = fx + s * e, fy
            d.ellipse((x - 80, y - 70, x, y + 10), fill="#FF3B6B")
            d.ellipse((x, y - 70, x + 80, y + 10), fill="#FF3B6B")
            d.polygon([(x - 78, y - 15), (x + 78, y - 15), (x, y + 90)], fill="#FF3B6B")
        d.arc((fx - 170, fy + 100, fx + 170, fy + 300), 15, 165, fill=o, width=W_)


def _accessory(d, acc, ink, cols):
    if acc == "party":
        d.polygon([(CX - 220, CY - 720), (CX + 220, CY - 720), (CX, CY - 1250)], fill=cols[3], outline=ink, width=36)
        d.ellipse((CX - 60, CY - 1330, CX + 60, CY - 1210), fill=cols[1], outline=ink, width=14)
    elif acc == "phones":
        d.arc((CX - 700, CY - 1000, CX + 700, CY + 300), 180, 360, fill=ink, width=70)
        for s in (-1, 1):
            d.rounded_rectangle((CX + s * 690 - 100, CY - 380, CX + s * 690 + 100, CY - 40), radius=70, fill=cols[3], outline=ink, width=30)
    elif acc == "blush":
        for s in (-1, 1):
            d.ellipse((CX + s * 380 - 90, CY + 50, CX + s * 380 + 90, CY + 150), fill="#FF8FA3")
    elif acc == "bow":
        for s in (-1, 1):
            d.polygon([(CX, CY - 700), (CX + s * 340, CY - 880), (CX + s * 340, CY - 520)], fill=cols[3], outline=ink, width=28)
        d.ellipse((CX - 70, CY - 770, CX + 70, CY - 630), fill=cols[3], outline=ink, width=24)


def _mascot(d, form, cols, ink, text):
    _, body, mood, acc = form.split(":")
    _body(d, body, cols, ink)
    _face(d, mood, ink, cols)
    _accessory(d, acc, ink, cols)
    if text:
        _text(d, text, (CX - 1300, CY + 900, CX + 1300, CY + 1560), cols[1] if cols[1] != "#FFFFFF" else cols[0], ink, 420)


def _reaction(d, form, cols, ink, text):
    kind = form.split(":")[1]
    text = text or "Loading Personality"
    if kind == "error":
        x0, y0, x1, y1 = CX - 1150, CY - 800, CX + 1150, CY + 800
        d.rounded_rectangle((x0, y0, x1, y1), radius=40, fill="#F2F2F2", outline=ink, width=40)
        d.rectangle((x0 + 20, y0 + 20, x1 - 20, y0 + 220), fill=cols[0])
        d.text((x0 + 80, y0 + 40), "ERROR", font=D._font(150), fill="#FFFFFF", stroke_width=3, stroke_fill=ink)
        d.ellipse((x0 + 110, y0 + 420, x0 + 410, y0 + 720), fill=cols[3], outline=ink, width=24)
        d.text((x0 + 224, y0 + 470), "!", font=D._font(220), fill="#FFFFFF")
        _text(d, text, (x0 + 500, y0 + 330, x1 - 120, y1 - 330), ink, "#F2F2F2", 300)
        d.rounded_rectangle((CX - 220, y1 - 300, CX + 220, y1 - 110), radius=30, fill=cols[1], outline=ink, width=22)
        d.text((CX - 70, y1 - 275), "OK", font=D._font(130), fill=ink)
    elif kind == "loading":
        m = re.search(r"(\d{1,3})\s*%", text)
        pct = min(100, int(m.group(1))) if m else 40 + sum(map(ord, text)) % 59
        _text(d, text, (CX - 1200, CY - 900, CX + 1200, CY + 100), cols[0], ink, 460)
        d.rounded_rectangle((CX - 1150, CY + 250, CX + 1150, CY + 500), radius=125, fill="#FFFFFF", outline=ink, width=36)
        fill_to = CX - 1110 + int(2220 * max(pct, 8) / 100)
        d.rounded_rectangle((CX - 1110, CY + 290, fill_to, CY + 460), radius=85, fill=cols[1])
        if not m:  # the caption has no percent of its own, so show one (never twice)
            d.text((CX - 150, CY + 650), f"{pct}%", font=D._font(330), fill=cols[2], stroke_width=14, stroke_fill=ink)
    elif kind == "battery":
        d.rounded_rectangle((CX - 1000, CY - 900, CX + 1000, CY - 100), radius=130, fill="#FFFFFF", outline=ink, width=50)
        d.rounded_rectangle((CX + 1000, CY - 640, CX + 1140, CY - 360), radius=50, fill=ink)
        d.rounded_rectangle((CX - 940, CY - 840, CX - 640, CY - 160), radius=70, fill=cols[3])
        _text(d, text, (CX - 1200, CY + 50, CX + 1200, CY + 1000), cols[1] if cols[1] != "#FFFFFF" else cols[0], ink, 420)
    elif kind == "sticky":
        note = Image.new("RGBA", (2000, 2000), (0, 0, 0, 0))
        nd = ImageDraw.Draw(note)
        nd.rectangle((60, 60, 1940, 1940), fill=cols[2] if cols[2] not in ("#FFFFFF",) else "#FFF3B0", outline=ink, width=36)
        nd.rectangle((700, 0, 1300, 160), fill=cols[1])
        _text(nd, text, (160, 300, 1840, 1800), ink, "#FFFFFF00", 380)
        note = note.rotate(-6, expand=True, resample=Image.BICUBIC)
        IMG_REF[0].paste(note, (CX - note.width // 2, CY - note.height // 2), note)
    else:  # speech bubble
        d.rounded_rectangle((CX - 1150, CY - 900, CX + 1150, CY + 400), radius=330, fill="#FFFFFF", outline=ink, width=44)
        d.polygon([(CX - 400, CY + 380), (CX - 120, CY + 380), (CX - 560, CY + 800)], fill="#FFFFFF", outline=ink, width=44)
        d.polygon([(CX - 390, CY + 370), (CX - 130, CY + 370), (CX - 540, CY + 700)], fill="#FFFFFF")
        _text(d, text, (CX - 960, CY - 760, CX + 960, CY + 280), ink, "#FFFFFF", 380)
        d.ellipse((CX + 400, CY + 520, CX + 800, CY + 920), fill=cols[0], outline=ink, width=34)
        d.ellipse((CX + 500, CY + 660, CX + 540, CY + 700), fill=ink)
        d.ellipse((CX + 660, CY + 660, CX + 700, CY + 700), fill=ink)
        d.arc((CX + 520, CY + 700, CX + 680, CY + 830), 20, 160, fill=ink, width=18)


def _hoop(d, cols, ink):
    R = 1380
    d.ellipse((CX - R - 70, CY - R - 70, CX + R + 70, CY + R + 70), outline="#8B5E34", width=80)
    d.ellipse((CX - R + 10, CY - R + 10, CX + R - 10, CY + R - 10), outline="#C8A165", width=50)
    d.ellipse((CX - R - 78, CY - R - 78, CX + R + 78, CY + R + 78), outline=ink, width=12)
    d.rounded_rectangle((CX - 150, CY - R - 190, CX + 150, CY - R - 20), radius=40, fill="#9AA0A6", outline=ink, width=14)
    d.rectangle((CX - 60, CY - R - 290, CX + 60, CY - R - 190), fill="#9AA0A6", outline=ink, width=12)


def render(form: str, hoop: bool, pal: str, text: str = "") -> bytes:
    """Master design PNG (3000x3600, transparent)."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    IMG_REF[0] = img
    cols, ink = _ink(pal)
    fam = form.split(":")[0]
    if fam == "cs":
        _cross(d, form, cols, ink)
    elif fam == "phulkari":
        _phulkari(d, form, cols, ink)
    elif fam == "kantha":
        _kantha(d, form, cols, ink)
    elif fam == "mandala":
        _mandala(d, form, cols, ink)
    elif fam == "paisley":
        _paisley(d, form, cols, ink)
    elif fam == "wreath":
        _wreath(d, form, cols, ink)
    elif fam == "sampler":
        _sampler(d, form, cols, ink, text)
    elif fam == "sprig":
        _sprig(d, form, cols, ink)
    elif fam == "mascot":
        _mascot(d, form, cols, ink, text)
    elif fam in ART3D:
        from . import pod_art3d
        with HEAVY:
            img = pod_art3d.render(form, pal, text)
            if fam in SOFT:  # smooth gradients make huge PNGs (8-12 MB) and every design is kept in the database, so these are saved at 1500x1800 (soft art loses nothing when printers scale it up)
                img = img.resize((W // 2, H // 2), Image.LANCZOS)
            out = io.BytesIO()
            img.save(out, "PNG", compress_level=6)  # optimize=True is 10x slower on gradient art
            del img
            data = out.getvalue()
            del out
            trim_memory()  # v24.55/56: hand the big working arrays back at once (Render's free server has only 512 MB)
        return data
    else:
        _reaction(d, form, cols, ink, text)
    if hoop and form.startswith(HOOPABLE):
        _hoop(d, cols, ink)
    if text and fam in ("cs", "phulkari", "kantha", "mandala", "paisley", "wreath", "sprig"):
        _text(d, text, (CX - 1250, CY + 1500, CX + 1250, CY + 1740), cols[1] if cols[1] != "#FFFFFF" else cols[0], ink, 330)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


# ---------------------------------------------------------------- per product fitting + mockups
def for_product(master: bytes, ptype: str) -> bytes:
    """Re-fit the master art to the print shape of a product (the art is cropped to its own edges, then scaled to fit with a margin)."""
    from . import pod_publish as PP
    cw, ch = PP.PRODUCT_TYPES.get(ptype, {}).get("canvas", (W, H))
    try:
        im = Image.open(io.BytesIO(master)).convert("RGBA")
    except Exception:
        return master
    box = im.split()[3].getbbox()
    if box:
        im = im.crop(box)
    fill = PP.PRODUCT_TYPES.get(ptype, {}).get("fill", 0.86)
    s = min(cw * fill / im.width, ch * fill / im.height)
    im = im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))), Image.LANCZOS)
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    if ptype == "mug" and im.width * 2.2 < cw:  # a wrap-around mug: the art is printed twice, once on each side of the handle
        for x in (cw // 4, cw * 3 // 4):
            canvas.paste(im, (x - im.width // 2, (ch - im.height) // 2), im)
    else:
        canvas.paste(im, ((cw - im.width) // 2, (ch - im.height) // 2), im)
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def _lum(hexcol: str) -> float:
    h = hexcol.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def mockup(master: bytes, ptype: str, pal: str = "", garment: str = "") -> bytes:
    with HEAVY:
        try:
            return _mockup(master, ptype, pal, garment)
        finally:
            trim_memory()


def _mockup(master: bytes, ptype: str, pal: str = "", garment: str = "") -> bytes:
    """A simple drawn product picture (1000x1000 JPEG) with the design on it. A plain illustration, NOT a photo of the real product."""
    from . import pod_publish as PP
    S = 1000
    cols = PALETTES.get(pal) or ["#888888"] * 5
    dark = sum(_lum(c) for c in cols[:3]) / 3 > 120  # bright art goes on a dark product
    base = "#1F2430" if dark else "#F4F1EA"
    if len(garment) == 6 and all(c in "0123456789abcdefABCDEF" for c in garment):  # v24.71: the colour the customer picked
        base = "#" + garment
    img = Image.new("RGB", (S, S), "#E9ECEF")
    d = ImageDraw.Draw(img)
    for y in range(S):
        d.line([(0, y), (S, y)], fill=(233 - y // 40, 236 - y // 40, 240 - y // 40))
    area = (300, 270, 700, 700)
    sh = "#00000033"
    if ptype in ("tshirt", "hoodie"):
        body = [(300, 170), (400, 150), (450, 190), (550, 190), (600, 150), (700, 170), (880, 300), (800, 400), (730, 350), (730, 880), (270, 880), (270, 350), (200, 400), (120, 300)]
        d.polygon(body, fill=base, outline="#00000040")
        d.polygon([(420, 150), (580, 150), (550, 230), (450, 230)] if ptype == "tshirt" else [(380, 130), (620, 130), (640, 260), (500, 330), (360, 260)], fill="#00000026")
        area = (330, 300, 670, 700)
    elif ptype == "mug":
        d.rounded_rectangle((250, 290, 690, 760), radius=40, fill=base, outline="#00000040", width=3)
        d.arc((640, 370, 860, 650), -80, 80, fill=base, width=48)
        d.ellipse((250, 260, 690, 330), fill="#00000022")
        area = (290, 360, 650, 690)
    elif ptype == "phone_case":
        d.rounded_rectangle((330, 120, 670, 880), radius=70, fill=base, outline="#00000040", width=3)
        d.rounded_rectangle((350, 140, 470, 250), radius=30, fill="#00000033")
        area = (350, 300, 650, 840)
    elif ptype == "poster":
        d.rectangle((250, 130, 750, 870), fill="#FFFFFF", outline="#222222", width=14)
        area = (290, 170, 710, 830)
    elif ptype == "tote":
        d.arc((380, 80, 620, 380), 180, 360, fill="#8B7355", width=26)
        d.rectangle((250, 300, 750, 880), fill="#EDE6D6" if not dark else "#2A2F3A", outline="#00000040", width=3)
        area = (300, 360, 700, 820)
    elif ptype == "bottle":
        d.rounded_rectangle((420, 80, 580, 170), radius=20, fill="#444B57")
        d.rounded_rectangle((350, 160, 650, 900), radius=110, fill=base, outline="#00000040", width=3)
        area = (370, 330, 630, 780)
    elif ptype == "mousepad":
        d.rounded_rectangle((120, 250, 880, 760), radius=60, fill=base, outline="#00000040", width=3)
        area = (170, 290, 830, 720)
    elif ptype in ("canvas", "framed_poster", "wallpaper", "tapestry", "puzzle", "shower_curtain", "notebook"):  # v24.66: a picture on a wall
        d.rectangle((60, 60, 940, 940), fill="#EFE9DD")
        w, h = ((560, 700) if ptype in ("framed_poster", "shower_curtain", "notebook") else (760, 560))
        x0, y0 = 500 - w // 2, 500 - h // 2
        d.rectangle((x0 - 14, y0 - 14, x0 + w + 14, y0 + h + 14), fill="#2B2B2B" if ptype != "tapestry" else "#8B7355")
        area = (x0, y0, x0 + w, y0 + h)
    elif ptype in ("blanket", "towel", "pillow", "apron", "desk_mat", "cap"):  # soft goods: a rounded cloth piece
        d.rounded_rectangle((150, 220, 850, 780) if ptype != "pillow" else (230, 230, 770, 770), radius=70 if ptype != "pillow" else 130, fill="#D8D2C4", outline="#00000040", width=3)
        area = (200, 270, 800, 730) if ptype != "pillow" else (290, 290, 710, 710)
    elif ptype in ("clock", "coaster"):
        d.ellipse((200, 200, 800, 800), fill="#FFFFFF", outline="#555555", width=14)
        area = (270, 270, 730, 730)
    else:  # sticker
        d.ellipse((200, 200, 800, 800), fill="#FFFFFF", outline="#CCCCCC", width=6)
        area = (260, 260, 740, 740)
    try:
        art = Image.open(io.BytesIO(for_product(master, ptype if ptype in PP.PRODUCT_TYPES else "tshirt"))).convert("RGBA")
    except Exception:
        art = None
    if art:
        box = art.split()[3].getbbox()
        if box:
            art = art.crop(box)
        aw, ah = area[2] - area[0], area[3] - area[1]
        s = min(aw / art.width, ah / art.height)
        art = art.resize((max(1, int(art.width * s)), max(1, int(art.height * s))), Image.LANCZOS)
        img.paste(art, (area[0] + (aw - art.width) // 2, area[1] + (ah - art.height) // 2), art)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88)
    return out.getvalue()
