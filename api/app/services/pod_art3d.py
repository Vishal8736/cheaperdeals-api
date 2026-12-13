"""POD art, part 2 (v24.52): faux-3D "inflated clay" art, 3D cartoon animals and mascots, texture art and 3D lettering. Everything is drawn by code (Pillow + numpy):
no photos, no copied characters. The animals are generic cute animals (bear, cat, bunny, panda, frog, owl, pig, chick), the mascots are the invented ones from pod_art.

How the 3D look is made: the silhouette is blurred into a height map, the light is computed from its slope (diffuse + a shiny highlight), a soft shadow goes under it. It is a
picture trick (like a clay or balloon toy), not a 3D model."""
from __future__ import annotations

import math
import random

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from . import pod_art as A
from . import pod_designer as D

W, H, CX, CY = A.W, A.H, A.CX, A.CY
HW, HH = W // 2, H // 2

SHAPES = A.SHAPES


def _rgb(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _lum(c: str) -> float:
    r, g, b = _rgb(c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


# ------------------------------------------------------------------ masks
def shape_mask(name: str, cx: float = CX, cy: float = CY, r: float = 1000, seed: int = 0) -> Image.Image:
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    if name == "circle":
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    elif name == "round":
        d.rounded_rectangle((cx - r, cy - r * 1.15, cx + r, cy + r * 1.15), radius=r * 0.35, fill=255)
    elif name == "arch":
        d.rectangle((cx - r * 0.85, cy - r * 0.2, cx + r * 0.85, cy + r * 1.2), fill=255)
        d.pieslice((cx - r * 0.85, cy - r * 1.3, cx + r * 0.85, cy + r * 0.4), 180, 360, fill=255)
    elif name == "heart":
        pts = []
        for i in range(120):
            t = i * math.pi * 2 / 120
            x = 16 * math.sin(t) ** 3
            y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
            pts.append((cx + x * r / 17.5, cy - y * r / 17.5 + r * 0.05))
        d.polygon(pts, fill=255)
    elif name == "star":
        pts = []
        for i in range(10):
            rr = r if i % 2 == 0 else r * 0.5
            t = -math.pi / 2 + i * math.pi / 5
            pts.append((cx + rr * math.cos(t), cy + r * 0.05 + rr * math.sin(t)))
        d.polygon(pts, fill=255)
        m = m.filter(ImageFilter.GaussianBlur(14)).point(lambda v: 255 if v > 128 else 0)  # soften the points a little
    elif name == "hex":
        d.polygon([(cx + r * math.cos(math.pi / 6 + i * math.pi / 3), cy + r * math.sin(math.pi / 6 + i * math.pi / 3)) for i in range(6)], fill=255)
    elif name == "blob":
        rnd = random.Random(seed * 31 + 7)
        rr = [r * (0.78 + 0.22 * rnd.random()) for _ in range(7)]
        pts = []
        for i in range(84):
            t = i * math.pi * 2 / 84
            k = i / 84 * 7
            a, b = int(k) % 7, (int(k) + 1) % 7
            f = k - int(k)
            f = f * f * (3 - 2 * f)
            pts.append((cx + (rr[a] + (rr[b] - rr[a]) * f) * math.cos(t), cy + (rr[a] + (rr[b] - rr[a]) * f) * math.sin(t)))
        d.polygon(pts, fill=255)
    elif name == "drop":
        pts = [(cx + r * 0.85 * math.sin(t) * math.sin(t / 2), cy - r * math.cos(t) + r * 0.05) for t in [i * math.pi * 2 / 90 for i in range(91)]]
        d.polygon(pts, fill=255)
    elif name == "cloud":
        for dx, dy, rr in ((-0.55, 0.15, 0.5), (0, -0.25, 0.68), (0.58, 0.1, 0.52), (0, 0.3, 0.5)):
            d.ellipse((cx + dx * r - rr * r, cy + dy * r - rr * r, cx + dx * r + rr * r, cy + dy * r + rr * r), fill=255)
    elif name == "flower":
        for k in range(6):
            t = k * math.pi / 3
            d.ellipse((cx + 0.55 * r * math.cos(t) - 0.45 * r, cy + 0.55 * r * math.sin(t) - 0.45 * r, cx + 0.55 * r * math.cos(t) + 0.45 * r, cy + 0.55 * r * math.sin(t) + 0.45 * r), fill=255)
        d.ellipse((cx - 0.5 * r, cy - 0.5 * r, cx + 0.5 * r, cy + 0.5 * r), fill=255)
    elif name == "moon":
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
        cut = Image.new("L", (W, H), 0)
        ImageDraw.Draw(cut).ellipse((cx - r * 0.35, cy - r * 1.1, cx + r * 1.55, cy + r * 0.9), fill=255)
        m = ImageChops.subtract(m, cut)
    else:  # diamond
        d.polygon([(cx, cy - r * 1.1), (cx + r * 0.75, cy), (cx, cy + r * 1.1), (cx - r * 0.75, cy)], fill=255)
    return m


def _edge_band(m_half: np.ndarray, px: int) -> np.ndarray:
    im = Image.fromarray((m_half * 255).astype("uint8"))
    inner = np.asarray(im.filter(ImageFilter.GaussianBlur(px))).astype(np.float32) / 255 > 0.985
    return np.clip(m_half - inner.astype(np.float32), 0, 1)


def _half(mask_full: Image.Image) -> np.ndarray:
    return np.asarray(mask_full.resize((HW, HH), Image.BILINEAR)).astype(np.float32) / 255


def _to_rgba(rgb_half: np.ndarray, mask_full: Image.Image) -> Image.Image:
    im = Image.fromarray(np.clip(rgb_half, 0, 255).astype("uint8")).resize((W, H), Image.BICUBIC).convert("RGBA")
    im.putalpha(mask_full.filter(ImageFilter.GaussianBlur(1.2)))
    return im


def _grad(t: np.ndarray, cols: list[str]) -> np.ndarray:
    """Cyclic colour ramp: t in [0,1) -> RGB through the given colours."""
    pts = [_rgb(c) for c in cols] + [_rgb(cols[0])]
    xs = np.linspace(0, 1, len(pts))
    return np.stack([np.interp(t, xs, [p[i] for p in pts]).astype(np.float32) for i in range(3)], axis=-1)


def _fbm(seed: int, octaves: int = 4, base: int = 4) -> np.ndarray:
    rng = np.random.default_rng(seed)
    acc, amp, tot = np.zeros((HH, HW), np.float32), 1.0, 0.0
    for o in range(octaves):
        n = base * 2 ** o
        small = rng.random((max(3, int(n * HH / HW) + 2), n + 2))
        im = Image.fromarray((small * 255).astype("uint8")).resize((HW, HH), Image.BICUBIC)
        acc += np.asarray(im).astype(np.float32) / 255 * amp
        tot += amp
        amp *= 0.5
    return acc / tot


def _yx():
    yy, xx = np.mgrid[0:HH, 0:HW]
    return yy.astype(np.float32), xx.astype(np.float32)


# ------------------------------------------------------------------ 3D
def inflate(mask_full: Image.Image, color: str, gloss: float = 0.7, depth: float = 1.0) -> Image.Image:
    """Shade a silhouette like an inflated toy: height from the blurred mask, light from the slope, a bright highlight."""
    m = mask_full.resize((HW, HH), Image.BILINEAR)
    b1 = np.asarray(m.filter(ImageFilter.GaussianBlur(26))).astype(np.float32) / 255
    b2 = np.asarray(m.filter(ImageFilter.GaussianBlur(110))).astype(np.float32) / 255
    h = 0.6 * b1 + 0.4 * b2
    gy, gx = np.gradient(h)
    k = 55 * depth
    nx, ny = -gx * k, -gy * k
    inv = 1 / np.sqrt(nx * nx + ny * ny + 1)
    nx, ny, nz = nx * inv, ny * inv, inv
    del gx, gy, inv
    L = np.array([-0.5, -0.62, 0.6], np.float32)
    L = L / np.linalg.norm(L)
    diff = np.clip(nx * L[0] + ny * L[1] + nz * L[2], 0, 1)
    Hh = L + np.array([0, 0, 1.0], np.float32)
    Hh = Hh / np.linalg.norm(Hh)
    spec = np.clip(nx * Hh[0] + ny * Hh[1] + nz * Hh[2], 0, 1) ** 38 * gloss
    base = np.array(_rgb(color), dtype=np.float32)
    rgb = base[None, None, :] * (0.34 + 0.8 * diff)[..., None] * (0.8 + 0.2 * np.clip(b1 * 1.6, 0, 1))[..., None] + spec[..., None] * 255 * 0.85
    return _to_rgba(rgb, mask_full)


def shadow(mask_full: Image.Image, dx=40, dy=70, blur=38, alpha=0.38) -> Image.Image:
    sh = ImageChops.offset(mask_full, dx, dy).filter(ImageFilter.GaussianBlur(blur)).point(lambda v: int(v * alpha))
    out = Image.new("RGBA", (W, H), (20, 20, 40, 0))
    out.putalpha(sh)
    return out


def _over(base: Image.Image, top: Image.Image) -> Image.Image:
    return Image.alpha_composite(base, top)


ANIMALS = A.ANIMALS


def _animal(d_main: list, d_alt: list, d_ink: list, kind: str):
    """Fills three lists of draw callables (body-colour parts, second-colour parts, dark/flat parts) for one animal; coordinates are around (CX, CY)."""
    def ell(x, y, rx, ry):
        return lambda d: d.ellipse((CX + x - rx, CY + y - ry, CX + x + rx, CY + y + ry), fill=255)

    def tri(p):
        return lambda d: d.polygon([(CX + a, CY + b) for a, b in p], fill=255)
    if kind == "bear":
        d_main += [ell(0, 0, 720, 680), ell(-540, -560, 270, 270), ell(540, -560, 270, 270)]
        d_alt += [ell(-540, -560, 140, 140), ell(540, -560, 140, 140), ell(0, 250, 340, 260)]
    elif kind == "panda":
        d_main += [ell(0, 0, 720, 680)]
        d_ink += [ell(-560, -560, 270, 270), ell(560, -560, 270, 270), ell(-290, -40, 190, 250), ell(290, -40, 190, 250)]
        d_alt += [ell(0, 250, 300, 230)]
    elif kind == "cat":
        d_main += [ell(0, 40, 780, 620), tri([(-740, -250), (-640, -820), (-190, -480)]), tri([(740, -250), (640, -820), (190, -480)])]
        d_alt += [tri([(-640, -330), (-600, -650), (-340, -470)]), tri([(640, -330), (600, -650), (340, -470)]), ell(-170, 250, 220, 170), ell(170, 250, 220, 170)]
    elif kind == "bunny":
        d_main += [ell(0, 120, 650, 600), ell(-300, -700, 190, 560), ell(300, -700, 190, 560)]
        d_alt += [ell(-300, -700, 100, 440), ell(300, -700, 100, 440), ell(0, 330, 300, 220)]
    elif kind == "frog":
        d_main += [ell(0, 120, 840, 560), ell(-420, -460, 260, 260), ell(420, -460, 260, 260)]
        d_alt += [ell(0, 330, 560, 190)]
        d_ink += []
    elif kind == "owl":
        d_main += [ell(0, 60, 680, 800), tri([(-640, -380), (-560, -860), (-230, -650)]), tri([(640, -380), (560, -860), (230, -650)])]
        d_alt += [ell(0, 330, 430, 480)]
    elif kind == "pig":
        d_main += [ell(0, 0, 740, 660), tri([(-700, -250), (-560, -760), (-190, -520)]), tri([(700, -250), (560, -760), (190, -520)])]
        d_alt += [ell(0, 230, 330, 240)]
    else:  # chick
        d_main += [ell(0, 120, 760, 740), ell(0, -690, 110, 190), ell(-170, -640, 100, 170), ell(170, -640, 100, 170)]
        d_alt += [ell(-680, 150, 190, 300), ell(680, 150, 190, 300)]


def _mask_from(fns) -> Image.Image:
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    for f in fns:
        f(d)
    return m


FACE_DY = {"bear": 0, "panda": 0, "cat": 40, "bunny": 160, "frog": 120, "owl": 0, "pig": -10, "chick": 140}


def _animal_extras(d, kind, ink, cols):
    if kind in ("bear", "panda", "cat", "pig", "bunny"):  # nose
        ny = {"bear": 230, "panda": 230, "cat": 215, "pig": 215, "bunny": 280}[kind]
        d.ellipse((CX - 70, CY + ny - 45, CX + 70, CY + ny + 45), fill=ink if kind != "pig" else "#B24A66")
    if kind == "pig":
        for s in (-1, 1):
            d.ellipse((CX + s * 105 - 28, CY + 205, CX + s * 105 + 28, CY + 285), fill="#B24A66")
    if kind == "cat":
        for s in (-1, 1):
            for k in (-1, 0, 1):
                d.line([(CX + s * 330, CY + 250 + k * 40), (CX + s * 700, CY + 220 + k * 100)], fill=ink, width=18)
    if kind == "frog":
        for s in (-1, 1):
            d.ellipse((CX + s * 420 - 130, CY - 590, CX + s * 420 + 130, CY - 330), fill="#FFFFFF", outline=ink, width=22)
            d.ellipse((CX + s * 420 - 55, CY - 520, CX + s * 420 + 55, CY - 410), fill=ink)
    if kind == "owl":
        for s in (-1, 1):
            d.ellipse((CX + s * 250 - 190, CY - 330, CX + s * 250 + 190, CY + 50), fill="#FFFFFF", outline=ink, width=24)
            d.ellipse((CX + s * 250 - 80, CY - 240, CX + s * 250 + 80, CY - 80), fill=ink)
        d.polygon([(CX - 90, CY + 90), (CX + 90, CY + 90), (CX, CY + 250)], fill="#F5A623", outline=ink)
    if kind == "chick":
        d.polygon([(CX - 110, CY + 230), (CX + 110, CY + 230), (CX, CY + 360)], fill="#F5A623", outline=ink)


def _animal3d(form: str, cols: list[str], ink: str) -> Image.Image:
    _, kind, mood, acc = form.split(":")
    main, alt, dark = [], [], []
    _animal(main, alt, dark, kind)
    c0 = "#F4F4F4" if kind == "panda" else cols[0]
    c1 = cols[1] if kind != "panda" else "#FFFFFF"
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mm = _mask_from(main + alt + dark)
    img = _over(img, shadow(mm))
    img = _over(img, inflate(_mask_from(main), c0))
    if dark:
        img = _over(img, inflate(_mask_from(dark), "#25252D"))
    if alt:
        img = _over(img, inflate(_mask_from(alt), c1, 0.6, 0.8))
    flat = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(flat)
    _animal_extras(d, kind, ink, cols)
    A._face(d, mood, ink if kind != "panda" else "#1C1C22", cols, dy=FACE_DY[kind])
    A._accessory(d, acc, ink, cols)
    return _over(img, flat)


def _body3d(form: str, cols: list[str], ink: str) -> Image.Image:
    _, body, mood, acc = form.split(":")
    m = Image.new("L", (W, H), 0)
    A._body(ImageDraw.Draw(m), body, ["#FFFFFF"] * 4, "#FFFFFF")
    m = m.point(lambda v: 255 if v > 100 else 0)
    img = _over(Image.new("RGBA", (W, H), (0, 0, 0, 0)), shadow(m))
    img = _over(img, inflate(m, cols[0]))
    flat = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(flat)
    for s in (-1, 1):  # soft cheeks make it read as a toy
        d.ellipse((CX + s * 400 - 80, CY + 30, CX + s * 400 + 80, CY + 120), fill="#FF8FA340")
    A._face(d, mood, ink, cols)
    A._accessory(d, acc, ink, cols)
    return _over(img, flat)


def _text_mask(text: str, box, cap=520) -> Image.Image:
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    x0, y0, x1, y1 = box
    lines = D._wrap(text.upper())
    fit = [D._fit(d, ln, x1 - x0, cap) for ln in lines]
    total = sum(b[3] - b[1] for _, _, b in fit) + 50 * (len(fit) - 1)
    scale = min(1.0, (y1 - y0) / max(total, 1))
    if scale < 1:
        fit = [D._fit(d, ln, int((x1 - x0) * scale), int(cap * scale)) for ln in lines]
        total = sum(b[3] - b[1] for _, _, b in fit) + 50 * (len(fit) - 1)
    y = y0 + ((y1 - y0) - total) // 2
    for ln, (f, sw, b) in zip(lines, fit):
        w, h = b[2] - b[0], b[3] - b[1]
        d.text((x0 + ((x1 - x0) - w) // 2 - b[0], y - b[1]), ln, font=f, fill=255, stroke_width=max(sw, 6), stroke_fill=255)
        y += h + 50
    return m


def _puffy(form: str, cols, ink, text):
    parts = form.split(":")
    c = int(parts[1])
    m = _text_mask(text, (CX - 1300, CY - 800, CX + 1300, CY + 800), 640)
    img = _over(Image.new("RGBA", (W, H), (0, 0, 0, 0)), shadow(m, 30, 55, 26, 0.45))
    if len(parts) > 2:  # a badge behind the words
        bm = shape_mask("blob", CX, CY, 1350, c + 3)
        img = _over(img, shadow(bm))
        img = _over(img, inflate(bm, cols[(c + 2) % 4], 0.5, 0.8))
    return _over(img, inflate(m, cols[c], 0.9, 1.2))


def _extrude(form: str, cols, ink, text):
    _, c, dr = form.split(":")
    c = int(c)
    dx, dy = ((-1, 1), (1, 1), (-1, -1), (1, -1))[int(dr)]
    m = _text_mask(text, (CX - 1150, CY - 750, CX + 1150, CY + 750), 600)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    side = Image.new("RGBA", (W, H), _rgb(cols[(c + 1) % 4]) + (255,))
    base = _rgb(cols[(c + 1) % 4])
    for i in range(70, 0, -2):
        layer = Image.new("RGBA", (W, H), tuple(int(v * (0.55 + 0.45 * (1 - i / 70))) for v in base) + (255,))
        layer.putalpha(ImageChops.offset(m, dx * i, dy * i))
        img = _over(img, layer)
    top = Image.new("RGBA", (W, H), _rgb(cols[c]) + (255,))
    top.putalpha(m)
    img = _over(img, top)
    ol = ImageChops.subtract(m.filter(ImageFilter.MaxFilter(9)), m)
    edge = Image.new("RGBA", (W, H), _rgb(ink) + (255,))
    edge.putalpha(ol)
    return _over(img, edge)


def _grunge(form: str, cols, ink, text):
    _, c = form.split(":")
    c = int(c)
    m = _text_mask(text, (CX - 1250, CY - 800, CX + 1250, CY + 800), 640)
    rng = np.random.default_rng(c * 17 + 5)
    n = Image.fromarray((rng.random((HH, HW)) * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(2.2)).resize((W, H), Image.BICUBIC)
    n2 = Image.fromarray((rng.random((HH // 6, HW // 6)) * 255).astype("uint8")).resize((W, H), Image.BICUBIC)
    worn = ImageChops.multiply(m, ImageChops.lighter(n.point(lambda v: 255 if v > 90 else 0), n2.point(lambda v: 255 if v > 120 else 0)))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh = Image.new("RGBA", (W, H), _rgb(ink) + (255,))
    sh.putalpha(ImageChops.offset(worn, 26, 26))
    img = _over(img, sh)
    fg = Image.new("RGBA", (W, H), _rgb(cols[c]) + (255,))
    fg.putalpha(worn)
    return _over(img, fg)


def _inflate_shapes(form: str, cols, ink):
    _, shape, arr = form.split(":")
    spots = {"single": [(CX, CY, 1000, 0)], "trio": [(CX - 560, CY + 180, 640, 0), (CX + 560, CY + 180, 640, 1), (CX, CY - 520, 760, 2)],
             "scatter": [(CX - 720, CY - 620, 520, 0), (CX + 700, CY - 520, 460, 1), (CX - 520, CY + 520, 600, 2), (CX + 640, CY + 600, 520, 3), (CX, CY, 440, 1)],
             "stack": [(CX, CY + 700, 780, 0), (CX, CY - 80, 620, 1), (CX, CY - 740, 460, 2)]}[arr]
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    groups: dict[int, list] = {}
    for x, y, r, ci in spots:
        groups.setdefault(ci % 4, []).append(shape_mask(shape, x, y, r, ci + 3))
    allm = Image.new("L", (W, H), 0)
    for ms in groups.values():
        for m in ms:
            allm = ImageChops.lighter(allm, m)
    img = _over(img, shadow(allm))
    for ci, ms in groups.items():
        u = Image.new("L", (W, H), 0)
        for m in ms:
            u = ImageChops.lighter(u, m)
        img = _over(img, inflate(u, cols[ci], 0.8, 1.0))
    return img


# ------------------------------------------------------------------ textures
def _compose(rgb: np.ndarray, mask_full: Image.Image, ink: str, outline: int = 6) -> Image.Image:
    mh = _half(mask_full)
    edge = _edge_band(mh, outline)[..., None]
    rgb = rgb * (1 - edge) + np.array(_rgb(ink), dtype=np.float32)[None, None, :] * edge
    return _to_rgba(rgb, mask_full)


def _marble(form, cols, ink, seed_shape):
    _, shape, seed = form.split(":")
    s = int(seed)
    yy, xx = _yx()
    n1, n2 = _fbm(s * 5 + 1, 4, 3), _fbm(s * 5 + 2, 3, 5)
    v = np.sin((xx * 0.0046 + yy * 0.0021) * (1 + s % 3 * 0.4) + 9 * n1 + 3.5 * n2)
    t = (v + 1) / 2
    rgb = _grad(t, cols[:4])
    vein = np.exp(-((t - 0.5) / 0.025) ** 2)[..., None]
    rgb = rgb * (1 - 0.45 * vein) + 255 * 0.45 * vein
    return _compose(rgb, shape_mask(shape, CX, CY, 1150, s), ink)


def _tiedye(form, cols, ink):
    _, shape, k = form.split(":")
    k = int(k)
    yy, xx = _yx()
    r = np.hypot(xx - HW / 2, yy - HH / 2 + 60)
    a = np.arctan2(yy - HH / 2 + 60, xx - HW / 2)
    v = r / 62 + 0.9 * np.sin(k * a + r / 95) + 1.4 * _fbm(k + 40, 3, 3)
    rgb = _grad(v % 1.0, cols[:4])
    return _compose(rgb, shape_mask(shape, CX, CY, 1150, k), ink)


def _wcolor(form, cols, ink):
    _, shape, seed = form.split(":")
    s = int(seed)
    base = shape_mask(shape, CX, CY, 1100, s)
    bh = _half(base)
    soft = np.asarray(Image.fromarray((bh * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(26))).astype(np.float32) / 255
    rough = soft + 0.55 * (_fbm(s * 3 + 9, 5, 4) - 0.5)
    alpha = np.clip((rough - 0.5) * 9, 0, 1)
    f1, f2 = _fbm(s + 100, 4, 3), _fbm(s + 200, 3, 2)
    rgb = _grad((f1 * 0.9 + f2 * 0.4) % 1.0, cols[:4])
    pool = _edge_band((alpha > 0.5).astype(np.float32), 14)[..., None]
    rgb = rgb * (1 - 0.28 * pool)
    paper = 0.96 + 0.08 * np.random.default_rng(s).random((HH, HW))
    rgb = rgb * paper[..., None]
    im = Image.fromarray(np.clip(rgb, 0, 255).astype("uint8")).resize((W, H), Image.BICUBIC).convert("RGBA")
    im.putalpha(Image.fromarray((alpha * 255).astype("uint8")).resize((W, H), Image.BICUBIC).filter(ImageFilter.GaussianBlur(2)))
    return im


def _halftone(form, cols, ink):
    _, shape, mode, dot = form.split(":")
    sp = {"0": 16, "1": 22, "2": 30}[dot]
    yy, xx = _yx()
    if mode == "radial":
        g = np.clip(1 - np.hypot(xx - HW / 2, yy - HH / 2 + 60) / 640, 0, 1)
    elif mode == "linear":
        g = np.clip(yy / HH * 1.25 - 0.1, 0, 1)
    else:
        g = np.clip((xx / HW + yy / HH) / 2 * 1.3 - 0.1, 0, 1)

    def dots(offx, gg):
        fx = ((xx + offx + (yy // sp % 2) * sp / 2) % sp) - sp / 2
        fy = (yy % sp) - sp / 2
        return (np.hypot(fx, fy) < gg * sp * 0.68).astype(np.float32)
    a = dots(0, g)
    b = dots(sp // 3, 1 - g) * (1 - a)
    mask_full = shape_mask(shape, CX, CY, 1150, 1)
    mh = _half(mask_full)
    col = np.zeros((HH, HW, 3), np.float32)
    col += a[..., None] * np.array(_rgb(cols[0]), np.float32) + b[..., None] * np.array(_rgb(cols[3]), np.float32)
    alpha = np.clip((a + b) * mh, 0, 1)
    ring = _edge_band(mh, 7)
    col = col * (1 - ring[..., None]) + np.array(_rgb(cols[1]), np.float32) * ring[..., None]
    alpha = np.clip(alpha + ring, 0, 1)
    im = Image.fromarray(np.clip(col, 0, 255).astype("uint8")).resize((W, H), Image.NEAREST).convert("RGBA")
    im.putalpha(Image.fromarray((alpha * 255).astype("uint8")).resize((W, H), Image.BILINEAR))
    return im


def _topo(form, cols, ink):
    _, shape, seed = form.split(":")
    s = int(seed)
    v = _fbm(s * 7 + 3, 4, 3)
    lv = 14 + s % 4 * 3
    f = (v * lv) % 1.0
    line = np.clip(1 - np.minimum(f, 1 - f) / 0.07, 0, 1)[..., None]
    rgb = np.array(_rgb(ink), np.float32)[None, None, :] * 0.9 * (1 - line) + _grad((v * 1.6) % 1.0, cols[:4]) * line
    return _compose(rgb, shape_mask(shape, CX, CY, 1150, s), cols[1], 9)


def _sunset(form, cols, ink):
    n = int(form.split(":")[1])
    yy, xx = _yx()
    cx, cy, r = HW / 2, HH / 2 - 40, 560
    inside = (np.hypot(xx - cx, yy - cy) < r).astype(np.float32)
    t = np.clip((yy - (cy - r)) / (2 * r), 0, 1)
    rgb = _grad(np.clip(t * 0.8, 0, 0.99), [cols[1], cols[0], cols[3]][:3] + [cols[3]])
    stripes = 8 + n * 2
    u = np.clip((t - 0.45) / 0.55, 0, 1)
    cut = (u > 0.02) & (((u * stripes) % 1.0) < (0.15 + 0.5 * u))
    alpha = inside * (~cut)
    im = Image.fromarray(np.clip(rgb, 0, 255).astype("uint8")).resize((W, H), Image.BICUBIC).convert("RGBA")
    im.putalpha(Image.fromarray((alpha * 255).astype("uint8")).resize((W, H), Image.BILINEAR))
    return im


def _terrazzo(form, cols, ink):
    _, shape, seed = form.split(":")
    s = int(seed)
    lights = sorted(cols[:4], key=_lum)
    base, chips = lights[-1], lights[:-1]
    rgb = Image.new("RGB", (HW, HH), _rgb(base))
    d = ImageDraw.Draw(rgb)
    rnd = random.Random(s * 13 + 1)
    for _ in range(110):
        x, y, r = rnd.randint(0, HW), rnd.randint(0, HH), rnd.randint(22, 90)
        pts = [(x + r * rnd.uniform(0.5, 1) * math.cos(a), y + r * rnd.uniform(0.5, 1) * math.sin(a)) for a in sorted(rnd.uniform(0, 6.28) for _ in range(rnd.randint(3, 6)))]
        d.polygon(pts, fill=_rgb(rnd.choice(chips)))
    return _compose(np.asarray(rgb).astype(np.float32), shape_mask(shape, CX, CY, 1150, s), ink, 8)


def _neon(form, cols, ink):
    _, shape, rings = form.split(":")
    rings = int(rings)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    for k in range(rings):
        m = shape_mask(shape, CX, CY, 1150 * (1 - 0.26 * k), 2)
        mh = _half(m)
        band = _edge_band(mh, 9)
        col = cols[k % 4]
        core = Image.fromarray((band * 255).astype("uint8")).resize((W, H), Image.BILINEAR)
        glow = core.filter(ImageFilter.GaussianBlur(34)).point(lambda v: min(255, int(v * 3.2)))
        g = Image.new("RGBA", (W, H), _rgb(col) + (255,))
        g.putalpha(glow)
        img = _over(img, g)
        white = tuple(int(c + (255 - c) * 0.6) for c in _rgb(col))
        c = Image.new("RGBA", (W, H), white + (255,))
        c.putalpha(core)
        img = _over(img, c)
    return img


def _papercut(form, cols, ink):
    _, shape, layers, seed = form.split(":")
    layers, s = int(layers), int(seed)
    cm = shape_mask(shape, CX, CY, 1150, s)
    ch = _half(cm)
    yy, xx = _yx()
    rgb = np.zeros((HH, HW, 3), np.float32)
    rgb[:] = np.array(_rgb(cols[3]), np.float32)
    rnd = random.Random(s * 11 + 5)
    sun = ((xx - HW * (0.4 + 0.2 * rnd.random())) ** 2 + (yy - HH * 0.34) ** 2) < 120 ** 2
    rgb[sun] = np.array(_rgb(cols[2]), np.float32)
    for k in range(layers):
        yb = HH * (0.42 + 0.5 * k / layers)
        f1, f2, ph = rnd.uniform(0.004, 0.011), rnd.uniform(0.012, 0.02), rnd.uniform(0, 6)
        wave = yb + 55 * np.sin(xx * f1 + ph) + 22 * np.sin(xx * f2 + ph * 2)
        lm = (yy > wave).astype(np.float32)
        sh = np.asarray(Image.fromarray((lm * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(16))).astype(np.float32) / 255
        sh = np.roll(sh, -22, axis=0) * 0.55
        rgb = rgb * (1 - sh[..., None] * (1 - lm[..., None]))
        col = np.array(_rgb(cols[k % 3]), np.float32) * (0.62 + 0.38 * (k / max(1, layers - 1)))
        rgb = rgb * (1 - lm[..., None]) + col[None, None, :] * lm[..., None]
    return _compose(rgb, cm, ink, 8)


TEX = {"marble": _marble, "tiedye": _tiedye, "wcolor": _wcolor, "halftone": _halftone, "topo": _topo, "sunset": _sunset, "terrazzo": _terrazzo, "neon": _neon, "papercut": _papercut}


def render(form: str, pal: str, text: str = "") -> Image.Image:
    cols, ink = A._ink(pal)
    fam = form.split(":")[0]
    text = text or "HELLO"
    if fam == "m3":
        return _body3d(form, cols, ink)
    if fam == "an3":
        return _animal3d(form, cols, ink)
    if fam == "inf":
        return _inflate_shapes(form, cols, ink)
    if fam == "puffy":
        return _puffy(form, cols, ink, text)
    if fam == "extr":
        return _extrude(form, cols, ink, text)
    if fam == "grunge":
        return _grunge(form, cols, ink, text)
    if fam in ("marble", "terrazzo"):
        return TEX[fam](form, cols, ink, None) if fam == "marble" else TEX[fam](form, cols, ink)
    return TEX[fam](form, cols, ink)
