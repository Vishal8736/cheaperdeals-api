"""The POD agent's job: every run it makes a few new designs and puts them on the chosen product types at every connected POD supplier."""
from __future__ import annotations


from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import AgentEvent, Connection, Design, PodItem
from . import pod_designer as D
from . import pod_limiter as LIM
from . import pod_publish as PP
from . import settings_service as S
from . import trends as TR
from .agents import event


def connections(db: Session) -> list[Connection]:
    return db.query(Connection).filter(Connection.kind == "supplier", Connection.enabled.is_(True), Connection.type.in_(("pod_printful", "pod_printify"))).order_by(Connection.id).all()


def _note_once(db: Session, message: str, level: str = "warn") -> None:
    """Say why nothing was made, but only when it changed since the last pod line (the agent runs every 30 minutes; the record must not fill up with repeats)."""
    last = db.query(AgentEvent).filter(AgentEvent.agent == "pod").order_by(AgentEvent.id.desc()).first()
    if not last or last.message != message[:500]:
        event(db, "pod", message, level)


def run(db: Session, rt, cfg) -> dict:
    if S.get_bool(db, "paused"):
        return {"paused": True}
    conns = connections(db)
    if not conns:
        _note_once(db, "POD: koi Printful/Printify connection chalu nahi, isliye design nahi bana (Connect page par jodo).")
        return {"none": True}
    cool = LIM.any_cooling()
    if cool > 0:  # a supplier said "too many requests": stay quiet until its pause is over (v24.54)
        _note_once(db, f"POD: supplier ne rate limit lagaya, {int(cool)} second ruk raha hoon (khud dobara chalega).", "info")
        return {"designs": 0, "products": 0, "errors": 0, "skipped": f"rate limit pause {int(cool)}s", "cooling": int(cool)}
    c = D.config(db)
    day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    unused_found = db.query(Design.id).filter(Design.source == "found", ~Design.id.in_(db.query(PodItem.design_id).filter(PodItem.design_id.isnot(None)))).subquery()
    made_today = db.query(Design).filter(Design.created_at >= day, ~Design.id.in_(db.query(unused_found.c.id))).count()  # v24.68: pool pictures count when they are used
    res = {"designs": 0, "products": 0, "errors": 0, "skipped": ""}
    # v24.51: a few failed items are retried on every run (not the ones that can never work: product not in the catalog, no public link ...)
    res["retried"] = retry_errors(db, rt, cfg, 3)
    db.commit()
    todo = min(c["batch"], c["daily"] - made_today)
    now = utcnow()
    todo = min(todo, LIM.allowance(c["daily"], made_today, now.hour + now.minute / 60.0, c["batch"]))  # v24.54: spread the day's designs over 24 hours instead of a burst
    from . import pod_autopilot as AP
    types = [t for t in c["types"] if t in PP.PRODUCT_TYPES and t not in AP.skipped(db)]  # v24.72: types the suppliers keep refusing rest for 3 days
    if not types:
        _note_once(db, "POD: koi product type chuna nahi, isliye design nahi bana (POD page par type chuno).")
        return {**res, "skipped": "koi product type chuna nahi"}
    if todo <= 0:
        _note_once(db, f"POD: aaj ki design limit poori ({made_today}/{c['daily']}), kal tak naya design nahi banega.", "info")
    trend_niche = TR.trending_niche(db, c["niches"])  # v24.5, opt-in (pod_trend_on): None unless it's ON, configured, and matches one of your own niches
    if trend_niche:
        res["trend_niche"] = trend_niche
    for i in range(max(0, todo)):
        if LIM.any_cooling() > 0:
            res["skipped"] = "supplier ne rate limit lagaya, baaki designs agli baar"
            break
        niche = trend_niche if (trend_niche and i == 0) else c["niches"][(db.query(Design).count()) % len(c["niches"])]
        win = AP.winner_niche(db, c["niches"])
        if win and not (trend_niche and i == 0) and (made_today + i) % 3 == 0:
            niche = win  # v24.72: every third design goes to the niche that really sold
        from . import pod_finder as FD
        if FD.use_found(db, made_today + i + 1):
            t0 = pick_type(db, types)  # v24.68: a public-domain picture found on the internet instead of a made design (every other design by default)
            fd = FD.next_design(db, niche, t0)
            if fd is not None:
                res["designs"] += 1
                event(db, "podfinder", f"Internet se mila: '{fd.text[:70]}' ({fd.palette}) {PP.PRODUCT_TYPES[t0].get('label', t0)} ke liye.", "ok")
                for conn in conns:
                    it = PP.publish_item(db, rt, cfg, fd, conn, t0)
                    res["products"] += 1 if it.status in ("created", "listed") else 0
                    res["errors"] += 1 if it.status == "error" else 0
                db.commit()
                continue
        pick = D.slogans(db, niche, 1)
        if not pick:
            res["skipped"] = f"'{niche}' ke naye slogans khatam (AI model jodo ya niche badlo)"
            _note_once(db, "POD: " + res["skipped"])
            break
        text, src = pick[0]
        from . import pod_guard
        if pod_guard.used(db, text):  # v24.66: same slogan in other words/case -> skip, never list a design twice
            res["skipped"] = "duplicate slogan roka (Listing Guard)"
            continue
        # v24.52: one agent step = ONE product. Pick the product that has the fewest listings so far, design a look that suits it, save it,
        # then put it on every connected supplier store and on our own website.
        t = pick_type(db, types)
        from . import pod_studio as ST
        sp = ST.plan(db, niche, text, t)  # v24.67: the AI designer team (falls back to the builtin picker when no provider / cap reached)
        d = D.make_design(db, niche, sp["text"], src, style=sp["style"], palette=sp["palette"], ptype=t)
        okq, whyq = ST.check(db, d, t)
        if not okq:
            ST.note(db, f"Quality Checker ne '{d.text[:50]}' ({t}) wapas bheja: {whyq}. Naya look bana raha hoon.", "warn")
            db.delete(d)
            db.flush()
            d = D.make_design(db, niche, sp["text"], src, ptype=t)
        if any(v == "ai" for v in sp["who"].values()):
            ST.note(db, f"AI designer team: '{d.text[:50]}' ({t}) - mood {sp['mood'] or '-'}, style {d.style}, palette {d.palette}.", "ok")
        res["designs"] += 1
        event(db, "pod", f"Design bana: '{text[:70]}' ({PP.PRODUCT_TYPES[t].get('label', t)} ke liye, niche {niche}, source {src}).", "ok")
        for conn in conns:
            it = PP.publish_item(db, rt, cfg, d, conn, t)
            res["products"] += 1 if it.status in ("created", "listed") else 0
            res["errors"] += 1 if it.status == "error" else 0
        db.commit()
    if res["designs"]:
        note = f"{res['designs']} naye design bane, {res['products']} product supplier par, {res['errors']} mein dikkat."
        if trend_niche:
            note += f" (Aaj YouTube par trending ke hisaab se '{trend_niche}' niche pehle banaya.)"
        event(db, "pod", note, "ok" if not res["errors"] else "warn")
    return res


def pick_type(db: Session, types: list[str]) -> str:
    """The enabled product type that has the fewest designs listed so far (ties: the order on the POD page), so every product gets its turn."""
    counts = {t: 0 for t in types}
    for ptype, n in db.query(PodItem.ptype, func.count(PodItem.id)).group_by(PodItem.ptype).all():
        if ptype in counts:
            counts[ptype] = n
    from . import pod_autopilot as AP
    bonus = AP.type_bonus(db)
    return min(types, key=lambda t: (counts[t] - bonus.get(t, 0), types.index(t)))


PERMANENT = ("nahi mila", "stock mein nahi", "public link", "push nahi karta", "variants nahi", "provider nahi")


def retry_errors(db: Session, rt, cfg, limit: int = 6, manual: bool = False) -> int:
    if LIM.any_cooling() > 0:
        return 0
    n = tried = 0  # n = how many worked this time
    for it in db.query(PodItem).filter(PodItem.status == "error").order_by(PodItem.id.desc()).limit(limit * 6).all():
        if tried >= limit:
            break
        if not manual and any(w in (it.error or "") for w in PERMANENT):
            continue
        d, conn = db.get(Design, it.design_id), db.get(Connection, it.connection_id)
        if d and conn and it.ptype in PP.PRODUCT_TYPES:
            tried += 1
            n += 1 if PP.publish_item(db, rt, cfg, d, conn, it.ptype).status != "error" else 0
    return n
