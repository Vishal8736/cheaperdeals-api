"""Ebook maker (v21): turns text into a clean PDF + cover, writes chapters with your AI model, and builds printable planners without any AI.

Honest limits: a real ebook needs an AI model (Base URL + key on the AI page) or your own text. Without one only the built-in planners/trackers can be
made (they are layouts, not prose). AI text is a first draft: the agent leaves it as a DRAFT until you approve it (or you turn auto-list on)."""
from __future__ import annotations

import io
import json
import logging
import re
import secrets
from decimal import Decimal
from xml.sax.saxutils import escape

from PIL import Image, ImageDraw
from sqlalchemy.orm import Session

from ..models import Ebook
from . import pod_designer as D
from . import settings_service as S

log = logging.getLogger("cheapedeal.ebook")

MAX_PDF = 15 * 1024 * 1024
MIN_CHAPTER_WORDS = 180
TOPICS = {
    "productivity": ["Deep Work Habits for Busy People", "The Morning Routine Reset", "Small Systems That Beat Procrastination"],
    "fitness": ["Home Workouts Without Equipment", "Walking Your Way to Fitness", "Build a Strength Habit in 20 Minutes a Day"],
    "money": ["A Simple Monthly Budget That Sticks", "Saving Your First Emergency Fund", "Smart Spending for Students"],
    "cooking": ["Weeknight Dinners in 30 Minutes", "Meal Prep for Beginners", "Budget Vegetarian Cooking"],
    "learning": ["How to Learn Any Skill Faster", "Study Smarter: Notes, Memory and Focus", "Learn Python by Building Small Projects"],
    "freelancing": ["Landing Your First Freelance Client", "Pricing Your Freelance Work", "A Freelancer's Weekly Operating System"],
}
# printable planners need no AI: kind -> (title template, subtitle, columns)
PLANNERS = {
    "habit": ("30-Day {n} Habit Tracker", "Tick one box a day. Thirty days. One small change at a time.", 30),
    "weekly": ("{n} Weekly Planner", "Fifty-two weekly pages: goals, tasks and a short review.", 52),
    "budget": ("{n} Monthly Budget Planner", "Twelve months of income, bills, savings and a one-line lesson.", 12),
    "gratitude": ("{n} Gratitude Journal", "Sixty days of three-line journaling.", 60),
}


def _safe(text: str) -> bool:
    """Titles: no brand/character/celebrity names, plain letters and common punctuation, 3-120 characters."""
    t = (text or "").strip()
    return 3 <= len(t) <= 120 and not D.BLOCKED.search(t) and bool(re.fullmatch(r"[A-Za-z0-9 '!?,.&:;()\-]+", t))


def words(text: str) -> int:
    return len(re.findall(r"\w+", text or ""))


# ---- PDF --------------------------------------------------------------------------------------------
def _para_xml(t: str) -> str:
    t = escape(t.strip())
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", t)


def build_pdf(title: str, subtitle: str, chapters: list[tuple[str, str]], author: str = "") -> tuple[bytes, int]:
    """Title page, contents, one section per chapter. Chapter body: blank line = new paragraph, '- ' starts a bullet, '## ' is a sub-heading."""
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import ListFlowable, ListItem, PageBreak, Paragraph, SimpleDocTemplate, Spacer

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontName="Helvetica", fontSize=11, leading=16.5, spaceAfter=7)
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], fontName="Helvetica-Bold", fontSize=22, leading=27, spaceAfter=14)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontName="Helvetica-Bold", fontSize=14, leading=18, spaceBefore=10, spaceAfter=6)
    big = ParagraphStyle("t", parent=ss["Title"], fontName="Helvetica-Bold", fontSize=32, leading=38, alignment=TA_CENTER)
    sub = ParagraphStyle("s", parent=body, fontSize=14, leading=20, alignment=TA_CENTER, textColor="#555555")
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=22 * mm, rightMargin=22 * mm, topMargin=22 * mm, bottomMargin=20 * mm, title=title[:120], author=author[:80] or "")
    flow = [Spacer(1, 60 * mm), Paragraph(_para_xml(title), big), Spacer(1, 8 * mm), Paragraph(_para_xml(subtitle), sub)]
    if author:
        flow += [Spacer(1, 30 * mm), Paragraph(_para_xml(author), sub)]
    flow += [PageBreak(), Paragraph("Contents", h1)]
    flow += [Paragraph(f"{i}. {_para_xml(h)}", body) for i, (h, _) in enumerate(chapters, 1)]
    for i, (head, text) in enumerate(chapters, 1):
        flow += [PageBreak(), Paragraph(f"{i}. {_para_xml(head)}", h1)]
        bullets: list = []

        def flush():
            if bullets:
                flow.append(ListFlowable([ListItem(Paragraph(_para_xml(b), body), leftIndent=12) for b in bullets], bulletType="bullet", start="•"))
                bullets.clear()
        for block in re.split(r"\n\s*\n", text.strip()):
            for line in block.splitlines():
                line = line.strip()
                if not line:
                    continue
                if line.startswith(("- ", "* ", "• ")):
                    bullets.append(line[2:])
                    continue
                flush()
                if line.startswith("## "):
                    flow.append(Paragraph(_para_xml(line[3:]), h2))
                else:
                    flow.append(Paragraph(_para_xml(line), body))
            flush()
    doc.build(flow)
    pdf = buf.getvalue()
    return pdf, max(1, len(re.findall(rb"/Type\s*/Page(?![a-z])", pdf)))


def planner_pdf(kind: str, name: str) -> tuple[bytes, int, str, str]:
    """A printable planner: (pdf, pages, title, subtitle). Pure layout, no AI. Each page has a heading, ruled boxes and a footer."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    tpl, subtitle, n = PLANNERS[kind]
    title = tpl.format(n=name.title())
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(title)
    W, H = A4
    c.setFont("Helvetica-Bold", 30)
    c.drawCentredString(W / 2, H - 230, title[:44])
    c.setFont("Helvetica", 14)
    c.drawCentredString(W / 2, H - 270, subtitle[:80])
    c.showPage()

    def head(t: str):
        c.setFont("Helvetica-Bold", 18)
        c.drawString(50, H - 60, t)
        c.setLineWidth(0.6)
        c.line(50, H - 70, W - 50, H - 70)

    def foot(i: int):
        c.setFont("Helvetica", 8)
        c.drawCentredString(W / 2, 28, f"{title}  ·  {i}")

    if kind == "habit":
        head("Habit grid: write the habit, then tick each day")
        c.setFont("Helvetica", 11)
        for r in range(8):
            y = H - 120 - r * 90
            c.drawString(50, y + 34, f"Habit {r + 1}: ______________________________")
            for d in range(n):
                x = 50 + (d % 15) * 33
                yy = y - (d // 15) * 30
                c.rect(x, yy, 26, 22)
                c.setFont("Helvetica", 6)
                c.drawString(x + 2, yy + 14, str(d + 1))
                c.setFont("Helvetica", 11)
        foot(2)
        c.showPage()
    elif kind == "weekly":
        for w in range(1, n + 1):
            head(f"Week {w}")
            c.setFont("Helvetica-Bold", 11)
            c.drawString(50, H - 100, "Top 3 goals")
            for i in range(3):
                c.line(50, H - 125 - i * 26, W - 50, H - 125 - i * 26)
            for d, day in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
                y = H - 230 - d * 62
                c.rect(50, y - 40, W - 100, 56)
                c.drawString(58, y + 2, day)
            c.drawString(50, 110, "Week review (one win, one lesson)")
            c.line(50, 85, W - 50, 85)
            c.line(50, 60, W - 50, 60)
            foot(w + 1)
            c.showPage()
    elif kind == "budget":
        months = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
        blocks = (("Income", 4, 50, H - 105), ("Bills", 8, W / 2 + 10, H - 105), ("Savings goals", 3, 50, H - 330), ("Spending", 8, W / 2 + 10, H - 330))
        for mi, m in enumerate(months):
            head(f"{m}: budget")
            c.setFont("Helvetica-Bold", 11)
            for label, rows, x, y in blocks:
                c.drawString(x, y, label)
                for r in range(rows):
                    c.line(x, y - 22 - r * 20, x + (W / 2 - 70), y - 22 - r * 20)
            c.drawString(50, 110, "One-line lesson this month")
            c.line(50, 85, W - 50, 85)
            foot(mi + 2)
            c.showPage()
    else:  # gratitude
        for d in range(1, n + 1):
            head(f"Day {d}")
            c.setFont("Helvetica", 12)
            for i in range(3):
                c.drawString(50, H - 120 - i * 80, f"{i + 1}. I am grateful for")
                c.line(50, H - 145 - i * 80, W - 50, H - 145 - i * 80)
            c.drawString(50, H - 400, "One small good thing I did today")
            c.line(50, H - 425, W - 50, H - 425)
            foot(d + 1)
            c.showPage()
    c.save()
    pdf = buf.getvalue()
    return pdf, max(1, len(re.findall(rb"/Type\s*/Page(?![a-z])", pdf))), title, subtitle


# ---- cover ------------------------------------------------------------------------------------------
def cover_png(title: str, subtitle: str = "", palette: str = "") -> bytes:
    """1200x1800 typographic cover (code-drawn: no stock photos, no copied art)."""
    from PIL import ImageColor
    keys = list(D.PALETTES)
    main, accent, dark = (ImageColor.getrgb(c) for c in D.PALETTES[palette if palette in D.PALETTES else keys[(len(title) * 7) % len(keys)]])
    W, H = 1200, 1800
    img = Image.new("RGB", (W, H), dark)
    d = ImageDraw.Draw(img)
    d.rectangle((60, 60, W - 60, H - 60), outline=main, width=10)
    d.rectangle((60, 1180, W - 60, 1230), fill=accent)
    y = 340
    for line in D._wrap(title.upper())[:5]:
        f, _sw, box = D._fit(d, line, W - 260, 170, 0.0)
        d.text(((W - (box[2] - box[0])) // 2 - box[0], y - box[1]), line, font=f, fill=main)
        y += (box[3] - box[1]) + 40
    if subtitle:
        f = D._font(46)
        yy = 1290
        for ln in re.findall(r".{1,36}(?:\s|$)", subtitle[:120])[:4]:
            ln = ln.strip()
            d.text(((W - d.textlength(ln, font=f)) // 2, yy), ln, font=f, fill=(255, 255, 255))
            yy += 62
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


# ---- AI writer --------------------------------------------------------------------------------------
class WriterError(Exception):
    pass


def _json_in(raw: str):
    m = re.search(r"(\{.*\}|\[.*\])", raw or "", re.S)
    if not m:
        raise WriterError("AI ka jawab JSON nahi tha")
    return json.loads(m.group(1))


def ai_book(db: Session, topic: str, niche: str, chapters: int = 6) -> dict:
    """-> {title, subtitle, description, chapters:[(heading, text)]}. Raises WriterError when no model is set up or the answer is too thin."""
    from . import assistant
    if not assistant.configured(db):
        raise WriterError("AI model nahi jura (AI page par Base URL + key daalo). Bina AI ke sirf planner/tracker ban sakte hain.")
    c = assistant.config(db)
    sysmsg = "You are a careful non-fiction author. Original text only: never copy books, never use brand names, celebrities, characters or quotes. No medical, legal or income promises."
    try:
        plan = _json_in(assistant.call_model(c, sysmsg + " Reply ONLY with JSON.", [],
                                             f'Plan a short practical ebook on "{topic}" for the niche "{niche}". JSON: {{"title":"...","subtitle":"...","description":"2-3 sentences","chapters":["chapter title", ...{chapters} items]}}'))
        heads = [str(h)[:90] for h in plan.get("chapters", []) if isinstance(h, str)][:chapters]
        title, subtitle, desc = str(plan.get("title", topic))[:120], str(plan.get("subtitle", ""))[:200], str(plan.get("description", ""))[:600]
        if len(heads) < 3 or not _safe(title):
            raise WriterError("AI ka plan kaam ka nahi tha (kam chapters ya title surakshit nahi)")
        out = []
        for h in heads:
            txt = assistant.call_model(c, sysmsg, [], f'Write the chapter "{h}" of the ebook "{title}". 350-500 words, plain text. Short paragraphs separated by blank lines; use "- " for any bullet list. '
                                                      "No chapter number, no heading line, no markdown headings.")
            txt = txt.strip()
            if words(txt) < MIN_CHAPTER_WORDS:
                raise WriterError(f"Chapter '{h}' bahut chhota aaya ({words(txt)} shabd)")
            out.append((h, txt))
    except WriterError:
        raise
    except Exception as e:
        raise WriterError(f"AI se likhwana nahi ho paya: {str(e)[:160]}")
    return {"title": title, "subtitle": subtitle, "description": desc, "chapters": out}


# ---- saving -----------------------------------------------------------------------------------------
def price_default(db: Session, source: str) -> Decimal:
    key, dflt = ("ebook_price_planner", "5.00") if source == "planner" else ("ebook_price", "9.00")
    try:
        return max(Decimal("0.99"), min(Decimal("199"), Decimal(S.get(db, key, dflt) or dflt))).quantize(Decimal("0.01"))
    except Exception:
        return Decimal(dflt)


def save(db: Session, *, title: str, subtitle: str, niche: str, description: str, chapters: list[tuple[str, str]] | None = None, pdf: bytes | None = None, pages: int = 0,
         source: str = "ai", price: Decimal | None = None, status: str | None = None) -> Ebook:
    title = re.sub(r"\s+", " ", title).strip()[:200]
    if not _safe(title):
        raise ValueError("Title surakshit nahi hai (brand/character/celebrity naam ya khali).")
    if pdf is None:
        if not chapters:
            raise ValueError("Ebook mein kam se kam ek chapter chahiye.")
        pdf, pages = build_pdf(title, subtitle, chapters)
    if len(pdf) > MAX_PDF:
        raise ValueError("PDF 15 MB se badi hai.")
    if not pdf.startswith(b"%PDF"):
        raise ValueError("Ye PDF file nahi lagti.")
    first = (chapters[0][1] if chapters else "").strip()
    sample = " ".join(first.split()[:90]) if first else ""
    auto = S.get(db, "ebook_autolist", "false") == "true"
    e = Ebook(token=secrets.token_hex(12), title=title, subtitle=subtitle[:300], niche=niche[:80], description=description[:1500], sample=sample,
              outline_json=json.dumps([h for h, _ in (chapters or [])]), price_usd=price or price_default(db, source), source=source, pages=pages, pdf=pdf,
              cover=cover_png(title, subtitle), status=status or ("listed" if auto and source != "upload" else "draft"))
    db.add(e)
    db.flush()
    return e


def make_planner(db: Session, kind: str, niche: str) -> Ebook:
    if kind not in PLANNERS:
        raise ValueError("Planner ka type galat hai.")
    name = re.sub(r"[^A-Za-z ]", "", niche).strip() or "Daily"
    pdf, pages, title, subtitle = planner_pdf(kind, name)
    return save(db, title=title, subtitle=subtitle, niche=niche, description=f"A printable {kind} planner: {subtitle} Download the PDF and print it as many times as you like.",
                pdf=pdf, pages=pages, source="planner")


def make_ai(db: Session, topic: str, niche: str) -> Ebook:
    b = ai_book(db, topic, niche)
    return save(db, title=b["title"], subtitle=b["subtitle"], niche=niche, description=b["description"], chapters=b["chapters"], source="ai")


def from_text(db: Session, title: str, niche: str, text: str, subtitle: str = "", description: str = "", price: Decimal | None = None) -> Ebook:
    """Your own writing: '# Chapter title' lines split it into chapters (no '#' = one chapter)."""
    parts = re.split(r"(?m)^#\s+(.+)$", text.strip())
    chapters = [(parts[i].strip()[:90], parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2) if parts[i + 1].strip()] if len(parts) > 2 else [("", text.strip())]
    if len(parts) > 2 and parts[0].strip():
        chapters.insert(0, ("Introduction", parts[0].strip()))
    if not chapters or words(" ".join(t for _, t in chapters)) < 150:
        raise ValueError("Text bahut chhota hai (kam se kam ~150 shabd chahiye).")
    return save(db, title=title, subtitle=subtitle, niche=niche, description=description or subtitle or title, chapters=[(h or title, t) for h, t in chapters], source="upload", price=price)


def config(db: Session) -> dict:
    return {"niches": [x.strip().lower() for x in S.get(db, "ebook_niches", "productivity,fitness,money").split(",") if x.strip()] or ["productivity"],
            "daily": max(1, min(10, int(S.get(db, "ebook_daily", "1") or 1))), "autolist": S.get(db, "ebook_autolist", "false") == "true",
            "price": S.get(db, "ebook_price", "9.00"), "price_planner": S.get(db, "ebook_price_planner", "5.00")}
