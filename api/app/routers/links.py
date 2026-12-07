"""Quick Links page (v24.20): Vishal's ask - "esme ak section add kar do jise har chij ka reference ka button ho
... jaha se sabhi platforms ke api key mill jayenge free me" - one page with a button for every external dashboard
this project touches (his own live Vercel/Render/GitHub/etc.) plus every platform's own free-API-key signup page,
researched and described in Hinglish. Read-only: this page saves nothing, it only reads settings already saved
elsewhere (Keys/Connect/Website/Business pages) and a static reference catalog."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login
from ..services import quicklinks
from .deps import get_db
from .ui import page

router = APIRouter(dependencies=[Depends(require_login)])


@router.get("/links", response_class=HTMLResponse)
def links_page(request: Request, db: Session = Depends(get_db)):
    return page(request, db, "links.html", live_setup=quicklinks.live_links(db), reference=quicklinks.REFERENCE)
