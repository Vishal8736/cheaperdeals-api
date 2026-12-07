"""v24.25: "ak advance MPC function add kar do" - Vishal's ask. This is the ADMIN control page (login + CSRF
protected, same as every other page): press Start, get a public MCP URL and a one-time Bearer token, point an MCP
client (Claude Code: `claude mcp add --transport http <name> <url> --header "Authorization: Bearer <token>"`) at it.

The real protocol endpoint (what an MCP client actually talks to) is a SEPARATE thing, mounted directly in
main.py at services/mcpserver.py's MOUNT_PATH - it is public (no login: an external client can't do cookie
login), gated only by the Bearer token. This file never touches that mount; it only manages the on/off flag and
the token, and shows the status page. See services/mcpserver.py for the full design/security notes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..security import require_login, verify_csrf
from ..services import mcpserver as M
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])


def _ctx(db: Session, cfg, new_token: str = "") -> dict:
    url = M.backend_url(db, cfg)
    mcp_url = M.public_url(db, cfg)
    ctx = {"on": M.is_on(db), "has_token": M.has_token(db), "mcp_url": mcp_url, "reachable": M.is_reachable(url), "new_token": new_token,
           "connect_cmd": "", "connect_link": "", "connect_bat": ""}
    if new_token:  # the token exists in plain text only right now: everything that contains it is built here, once
        ctx.update(connect_cmd=M.connect_command(mcp_url, new_token), connect_link=M.connect_url(mcp_url, new_token), connect_bat=M.connect_bat(mcp_url, new_token))
    return ctx


@router.get("/mcp", response_class=HTMLResponse)
def mcp_page(request: Request, db: Session = Depends(get_db)):
    return page(request, db, "mcp.html", **_ctx(db, request.app.state.cfg))


@router.post("/mcp/start", dependencies=[Depends(verify_csrf)])
def mcp_start(request: Request, db: Session = Depends(get_db)):
    token = M.generate_token(db)
    db.commit()
    flash(request, "ok", "MCP server chalu ho gaya. Neeche token sirf ABHI dikhega - kahi save kar lo, dobara nahi dikhega.")
    return page(request, db, "mcp.html", **_ctx(db, request.app.state.cfg, new_token=token))


@router.post("/mcp/regenerate", dependencies=[Depends(verify_csrf)])
def mcp_regenerate(request: Request, db: Session = Depends(get_db)):
    token = M.generate_token(db)  # overwrites the old secret - old token stops working immediately
    db.commit()
    flash(request, "warn", "Naya token ban gaya, purana turant band ho gaya. Jahan bhi purana token use kiya tha wahan naya daalo.")
    return page(request, db, "mcp.html", **_ctx(db, request.app.state.cfg, new_token=token))


@router.post("/mcp/stop", dependencies=[Depends(verify_csrf)])
def mcp_stop(request: Request, db: Session = Depends(get_db)):
    M.turn_off(db)
    db.commit()
    flash(request, "warn", "MCP server band ho gaya. URL ab 404 dega - koi bhi Claude Code session ab is project ko control nahi kar sakta.")
    return back("/mcp")
