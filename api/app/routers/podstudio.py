"""POD > Designer AI tab (v24.67): the AI designer team's status, switch, daily cap, a test brief and what it decided lately."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import pod_publish as PP, pod_studio as ST
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/pod/studio", response_class=HTMLResponse)
def studio_page(request: Request, db: Session = Depends(get_db)):
    ok, why = ST.ready(db)
    return page(request, db, "podstudio.html", view="studio", podtab="studio", roles=ST.ROLES, on=ST.enabled(db), cap=ST.daily_cap(db), used=ST.calls_today(db), ready=ok, why=why,
                log=ST.history(db), types=PP.PRODUCT_TYPES, test=request.session.pop("studio_test", None))


@router.post("/pod/studio/settings", dependencies=[Depends(verify_csrf)])
def studio_settings(request: Request, on: str = Form("on"), cap: str = Form("150"), db: Session = Depends(get_db)):
    S.set_value(db, "pod_studio_on", "false" if on == "off" else "true")
    try:
        S.set_value(db, "pod_studio_daily", str(max(0, min(2000, int(cap)))))
    except ValueError:
        flash(request, "warn", "Limit ek number honi chahiye.")
    db.commit()
    flash(request, "ok", "Designer AI settings save ho gayi.")
    return back("/pod/studio")


@router.post("/pod/studio/test", dependencies=[Depends(verify_csrf)])
def studio_test(request: Request, niche: str = Form("gym motivation"), text: str = Form("Sweat Now Shine Later"), ptype: str = Form("tshirt"), db: Session = Depends(get_db)):
    """A trial brief: the team decides, nothing is made or listed."""
    if ptype not in PP.PRODUCT_TYPES:
        ptype = "tshirt"
    p = ST.plan(db, niche.strip()[:80], text.strip()[:120], ptype)
    db.commit()
    request.session["studio_test"] = {k: p.get(k) for k in ("text", "style", "palette", "mood", "who", "note")}
    return back("/pod/studio")
