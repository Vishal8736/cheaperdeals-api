"""Business switchboard: every business has its own ON/OFF; pick any set and Start/Stop them together.
Websites are grouped into 2 merged sites (shop, content) - see services/business.py's SITES."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import business as BZ
from ..services import mode as MODE
from ..services import settings_service as S
from .deps import get_db
from .ui import back, engine_switch, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/business", response_class=HTMLResponse)
def business_page(request: Request, db: Session = Depends(get_db)):
    rows = BZ.status(db)
    sites = BZ.site_status(db)
    return page(request, db, "business.html", rows=rows, sites=sites, running=not S.get_bool(db, "paused") and S.get_bool(db, "engine_started_once"))


@router.post("/business/toggle", dependencies=[Depends(verify_csrf)])
def business_toggle(request: Request, key: str = Query(...), on: str = Form("0"), db: Session = Depends(get_db)):
    if key not in BZ.BY_KEY or not BZ.BY_KEY[key].built:
        flash(request, "warn", "Ye business abhi bana nahi hai.")
        return back("/business")
    MODE.set_on(db, key, on == "1")
    db.commit()
    sched = getattr(request.app.state, "scheduler", None)
    if on == "1" and sched is not None:
        sched.kick()
    flash(request, "ok", f"{BZ.BY_KEY[key].label}: {'ON' if on == '1' else 'OFF'}. Baaki business waise hi chalte rahenge.")
    return back("/business")


@router.post("/business/bulk", dependencies=[Depends(verify_csrf)])
def business_bulk(request: Request, action: str = Form(...), keys: list[str] = Form([]), db: Session = Depends(get_db)):
    built = [b.key for b in BZ.BUSINESSES if b.built]
    chosen = built if action in ("start_all", "stop_all") else [k for k in keys if k in built]
    if not chosen:
        flash(request, "warn", "Pehle kam se kam ek business tick karo.")
        return back("/business")
    if action in ("start", "start_all"):
        BZ.start_selected(db, chosen)
        db.commit()
        for k in BZ.deploy_due(db, chosen):  # each business's own website is refreshed in the background (minutes)
            BZ.deploy_async(request.app.state.database, k)
        return engine_switch("start", request, "/business", "", db)  # same Start as the top bar: also checks/updates Render + Vercel
    BZ.stop_selected(db, chosen)
    db.commit()
    flash(request, "warn", "Band kiye: " + ", ".join(BZ.BY_KEY[k].label for k in chosen) + ". Baaki business chalte rahenge.")
    return back("/business")


@router.post("/business/site", dependencies=[Depends(verify_csrf)])
def business_site(request: Request, key: str = Form(...), url: str = Form(""), db: Session = Depends(get_db)):
    err = BZ.set_site(db, key, url) if key in BZ.SITE_BY_KEY else "Galat website."
    db.commit()
    flash(request, "bad" if err else "ok", err or "Website ka link save ho gaya.")
    return back("/business")


@router.post("/business/domain", dependencies=[Depends(verify_csrf)])
def business_domain(request: Request, key: str = Form(...), domain: str = Form(""), db: Session = Depends(get_db)):
    r = BZ.attach_domain(db, key, domain)
    db.commit()
    flash(request, "ok" if r["ok"] else "bad", r["msg"] + (" DNS: " + " | ".join(r["dns"]) if r.get("dns") else ""))
    return back("/business")


@router.post("/business/deploy", dependencies=[Depends(verify_csrf)])
def business_deploy(request: Request, key: str = Form(...), project: str = Form(""), db: Session = Depends(get_db)):
    from ..services import hosting
    project = (project or BZ.default_project(db, key)).strip().lower()
    if key not in BZ.SITE_BY_KEY:
        flash(request, "bad", "Galat website.")
    elif not hosting.valid_project_name(project):
        flash(request, "bad", "Project ka naam chhote akshar, number aur '-' mein hona chahiye (jaise cheaperdeals-shop).")
    elif not S.get(db, "host_backend_url", "").startswith("https://"):
        flash(request, "warn", "Pehle Start se backend (Render) jodo: alag website ko backend ka https address chahiye.")
    else:
        BZ.deploy_async(request.app.state.database, key, project)
        flash(request, "ok", f"{BZ.SITE_BY_KEY[key].label} '{project}' par deploy ho rahi hai (kuch minute). Neeche haal dikhega.")
    return back("/business")
