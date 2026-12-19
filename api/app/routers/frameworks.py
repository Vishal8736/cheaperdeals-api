"""One section per framework (v24.67): live workflow, agents with run/open buttons, and shortcuts to everything that manages it."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import frameworks as F
from ..services.job_runner import run_job
from .deps import get_db, get_rt
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/fw/{key}", response_class=HTMLResponse)
def fw_workflow(key: str, request: Request, db: Session = Depends(get_db)):
    if key not in F.FRAMEWORKS:
        raise HTTPException(404, "Not Found")
    return page(request, db, "framework.html", tab="workflow", podtab="workflow", view_name=key, v=F.view(db, key))


@router.get("/fw/{key}/agents", response_class=HTMLResponse)
def fw_agents(key: str, request: Request, db: Session = Depends(get_db)):
    if key not in F.FRAMEWORKS:
        raise HTTPException(404, "Not Found")
    return page(request, db, "framework.html", tab="agents", podtab="agents", view_name=key, v=F.view(db, key))


@router.get("/partials/fw/{key}", response_class=HTMLResponse)
def fw_live(key: str, request: Request, tab: str = "workflow", db: Session = Depends(get_db)):
    if key not in F.FRAMEWORKS:
        raise HTTPException(404, "Not Found")
    return request.app.state.templates.TemplateResponse(request, "partials/_fwlive.html", {"v": F.view(db, key), "tab": tab})


@router.post("/fw/{key}/run/{job}", dependencies=[Depends(verify_csrf)])
def fw_run(key: str, job: str, request: Request, db: Session = Depends(get_db), rt=Depends(get_rt)):
    if key not in F.FRAMEWORKS or job not in F.FRAMEWORKS[key]["jobs"]:
        raise HTTPException(404, "Not Found")
    res = run_job(db, rt, job, trigger="manual")
    flash(request, "warn" if res.get("skipped") else "ok", ("Ye framework band hai (Business page par ON karo)." if res.get("skipped") else "Agent chala diya. Neeche live dikh raha hai."))
    return back(f"/fw/{key}/agents")
