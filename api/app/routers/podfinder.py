"""POD > Design Finder tab (v24.68): switch, share, bulk download into the pool, what is in the pool and where every picture came from."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import pod_finder as FD
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/pod/finder", response_class=HTMLResponse)
def finder_page(request: Request, db: Session = Depends(get_db)):
    return page(request, db, "podfinder.html", view="finder", podtab="finder", on=FD.enabled(db), share=FD.share(db), pool_wall=FD.pool_size(db, "wall"), pool_badge=FD.pool_size(db, "badge"),
                sources=FD.SOURCES, log=FD.history(db, 40), terms=FD.TERMS)


@router.post("/pod/finder/settings", dependencies=[Depends(verify_csrf)])
def finder_settings(request: Request, on: str = Form("on"), share: str = Form("50"), db: Session = Depends(get_db)):
    S.set_value(db, "pod_finder_on", "false" if on == "off" else "true")
    try:
        S.set_value(db, "pod_finder_share", str(max(0, min(100, int(share)))))
    except ValueError:
        flash(request, "warn", "Hissa ek number (0-100) hona chahiye.")
    db.commit()
    flash(request, "ok", "Design Finder settings save ho gayi.")
    return back("/pod/finder")


@router.post("/pod/finder/bulk", dependencies=[Depends(verify_csrf)])
def finder_bulk(request: Request, niche: str = Form(""), group: str = Form("wall"), count: str = Form("10"), db: Session = Depends(get_db)):
    try:
        n = int(count)
    except ValueError:
        n = 10
    r = FD.bulk(db, niche.strip()[:60], "badge" if group == "badge" else "wall", n)
    db.commit()
    flash(request, "ok" if r["got"] else "warn", f"{r['got']} design pool me aaye, {r['failed']} fail, {r['skipped']} pehle se the." + (" Dikkat: " + "; ".join(r["errors"][:3]) if r["errors"] else ""))
    return back("/pod/finder")
