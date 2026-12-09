"""AI Coder Agents page: pick one connected AI model, have it review this project's OWN agents one by one, and
apply only what you Accept. v24.9 adds a project-wide "AI Recommends" button (gap analysis across every agent) and
a free-text custom-task box (your own instruction, run against one agent or all of them). See services/coder.py
for the safety rules, unchanged by either addition. v24.9.1: this project has exactly one internal account, so
this page (like every other page) just needs require_login - there is no separate admin role any more.

v24.13 adds an "IDE" tab (default) alongside the original agent-review workflow (now the "Review" tab), query-param
tabbed like /pnl (?tab=ide|review): a real file tree + syntax-highlighted editor over the whole project, so the
owner can browse and hand-edit any allowed file himself - see services/ide.py for why this is a completely
separate, human-only write path from the AI's own suggest_fix pipeline below.

v24.19 adds a real "Terminal" panel to the IDE tab (/coder/terminal below) - runs one shell command and returns
its output. See services/ide.py's run_command() docstring for the full (deliberately un-sandboxed) security
model: it is exactly as powerful as the owner's own terminal on this same computer, gated behind nothing more
(and nothing less) than the same require_login + verify_csrf every other state-changing route here already uses."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from ..models import CodeSuggestion
from ..security import require_login, verify_csrf
from ..services import agents as A
from ..services import assistant as AI
from ..services import coder as CODER
from ..services import ide as IDE
from ..services import settings_service as S
from .deps import get_db
from .ui import back, flash, page

router = APIRouter(dependencies=[Depends(require_login)])
TABS = ("ide", "review")


def _rows(db: Session) -> dict[str, list[CodeSuggestion]]:
    out: dict[str, list[CodeSuggestion]] = {}
    for s in db.query(CodeSuggestion).order_by(CodeSuggestion.id.desc()).limit(300).all():
        out.setdefault(s.agent, []).append(s)
    return out


@router.get("/coder", response_class=HTMLResponse)
def coder_page(request: Request, tab: str = "ide", db: Session = Depends(get_db)):
    tab = tab if tab in TABS else "ide"
    c = AI.config(db)
    models = AI.models_of(c)
    chosen = S.get(db, "coder_model", "") or (models[0] if models else "")
    chosen_skill = S.get(db, "coder_skill", "") or "bug"
    agents_list = [(i + 1, key, a) for i, (key, a) in enumerate(A.AGENTS.items())]
    pending_by_file = CODER.pending_by_file(db) if tab == "ide" else {}
    chat_history = CODER.recent_chat_changes(db) if tab == "ide" else []
    return page(request, db, "coder.html", tab=tab, ai=c, ai_on=AI.configured(db), models=models, chosen=chosen,
                skills=CODER.SKILLS, chosen_skill=chosen_skill, agents_list=agents_list, suggestions=_rows(db),
                stats=CODER.stats(db) if tab == "review" else {}, diff_lines=CODER.diff_lines,
                last_test_ok=S.get(db, "coder_last_test_ok", ""), last_test_at=S.get(db, "coder_last_test_at", ""),
                ide_tree=IDE.tree() if tab == "ide" else {}, pending_by_file=pending_by_file, chat_history=chat_history)


# ---- IDE tab: file tree, raw read/save/new/delete, manual test run - a human-only path, see services/ide.py ----
@router.get("/coder/file")
def coder_file(path: str = ""):
    ok, content = IDE.read(path)
    if not ok:
        return JSONResponse({"ok": False, "error": content}, status_code=404)
    return JSONResponse({"ok": True, "content": content, "lang": IDE.lang_for(path)})


@router.post("/coder/file/save", dependencies=[Depends(verify_csrf)])
async def coder_file_save(request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Bad request")
    if not isinstance(body, dict):
        raise HTTPException(400, "Bad request")
    content = body.get("content", "")
    if not isinstance(content, str):
        raise HTTPException(400, "Bad request")
    ok, msg = IDE.write(str(body.get("path", "")), content)
    return JSONResponse({"ok": ok, "message": msg})


@router.post("/coder/file/new", dependencies=[Depends(verify_csrf)])
async def coder_file_new(request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Bad request")
    if not isinstance(body, dict):
        raise HTTPException(400, "Bad request")
    ok, msg = IDE.create(str(body.get("path", "")))
    return JSONResponse({"ok": ok, "message": msg})


@router.post("/coder/file/delete", dependencies=[Depends(verify_csrf)])
async def coder_file_delete(request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Bad request")
    if not isinstance(body, dict):
        raise HTTPException(400, "Bad request")
    ok, msg = IDE.delete(str(body.get("path", "")))
    return JSONResponse({"ok": ok, "message": msg})


@router.post("/coder/test-run", dependencies=[Depends(verify_csrf)])
def coder_test_run(db: Session = Depends(get_db)):
    """Owner clicks 'Test Chalao' in the IDE tab, whenever they want confidence - NOT run automatically on every
    save (unlike the AI's own Accept, which always re-tests immediately, because the owner does not review an AI
    patch as closely as his own typing). Records under the same keys Accept uses, so 'Live par bhejo' sees it."""
    return JSONResponse({"ok": True, "result": CODER.run_tests_and_record(db)})


@router.post("/coder/terminal", dependencies=[Depends(verify_csrf)])
async def coder_terminal(request: Request):
    """v24.19: the IDE tab's 'Terminal' panel - runs ONE real shell command on this computer, in the project
    folder, and returns its output. Nothing here is persisted to the database (see services/ide.py's
    run_command() docstring for why) - this route is a thin JSON wrapper around that function."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Bad request")
    if not isinstance(body, dict):
        raise HTTPException(400, "Bad request")
    cmd = str(body.get("cmd", "") or "")
    return JSONResponse(IDE.run_command(cmd))


@router.post("/coder/chat", dependencies=[Depends(verify_csrf)])
async def coder_chat(request: Request, db: Session = Depends(get_db)):
    """v24.14: the IDE tab's "jaise Claude Code" chat - one free-form prompt, answered by CODER.chat_turn(), which
    reads/searches/writes the real project itself (no Accept click) with its own auto-revert-on-failing-test
    safety net. See that function's docstring for the full design; this route is a thin JSON wrapper around it."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Bad request")
    if not isinstance(body, dict):
        raise HTTPException(400, "Bad request")
    message = str(body.get("message", "") or "")
    history = body.get("history") or []
    if not isinstance(history, list):
        history = []
    open_file = str(body.get("open_file", "") or "").strip()
    model = S.get(db, "coder_model", "")
    if open_file:
        message = f"(Abhi IDE mein ye file khuli hai: {open_file})\n{message}"
    res = CODER.chat_turn(db, request.app.state.cfg, model, message, history)
    return JSONResponse(res)


@router.post("/coder/model", dependencies=[Depends(verify_csrf)])
def coder_set_model(request: Request, db: Session = Depends(get_db), model: str = Form("")):
    model = model.strip()
    if not model:
        flash(request, "error", "Model chuno.")
    else:
        S.set_value(db, "coder_model", model)
        flash(request, "ok", f"Model set kar diya: {model}")
    return back("/coder?tab=review")


def _use_skill(db: Session, skill: str) -> str:
    skill = skill.strip() or S.get(db, "coder_skill", "") or "bug"
    if skill not in CODER.SKILLS:
        skill = "bug"
    S.set_value(db, "coder_skill", skill)
    return skill


@router.post("/coder/skill", dependencies=[Depends(verify_csrf)])
def coder_set_skill(request: Request, db: Session = Depends(get_db), skill: str = Form("")):
    use_skill = _use_skill(db, skill)
    flash(request, "ok", f"Skill set kar diya: {CODER.SKILLS[use_skill]['label']}")
    return back("/coder?tab=review")


@router.post("/coder/analyze/{agent_key}", dependencies=[Depends(verify_csrf)])
def coder_analyze(agent_key: str, request: Request, db: Session = Depends(get_db), model: str = Form(""), skill: str = Form("")):
    if agent_key not in A.AGENTS:
        raise HTTPException(404, "Unknown agent")
    use_model = model.strip() or S.get(db, "coder_model", "")
    use_skill = _use_skill(db, skill)
    if use_model:
        S.set_value(db, "coder_model", use_model)
    res = CODER.analyze(db, agent_key, use_model, use_skill)
    label = CODER.SKILLS[use_skill]["label"]
    if not res["ok"]:
        flash(request, "error", res["error"])
    elif res["created"] == 0:
        flash(request, "ok", f"{A.AGENTS[agent_key]['name']} ({label}): AI ko kuch nahi mila (ya jawab samajh nahi aaya).")
    else:
        flash(request, "ok", f"{A.AGENTS[agent_key]['name']} ({label}): {res['created']} sujhaav mile, neeche dekho.")
    return back("/coder?tab=review")


@router.post("/coder/team-review/{agent_key}", dependencies=[Depends(verify_csrf)])
def coder_team_review(agent_key: str, request: Request, db: Session = Depends(get_db), model: str = Form("")):
    """'Multiple agents' on one click: a few review lenses (bug/security/perf) on the same project-agent."""
    if agent_key not in A.AGENTS:
        raise HTTPException(404, "Unknown agent")
    use_model = model.strip() or S.get(db, "coder_model", "")
    if not use_model:
        flash(request, "error", "Pehle ek AI model chuno.")
        return back("/coder?tab=review")
    S.set_value(db, "coder_model", use_model)
    res = CODER.team_review(db, agent_key, use_model)
    msg = f"{A.AGENTS[agent_key]['name']} - Team Review ({', '.join(CODER.SKILLS[k]['label'] for k in CODER.TEAM_SKILLS)}): {res['created']} sujhaav mile."
    if res["failed"]:
        msg += " Ye lens nahi chali: " + ", ".join(res["failed"])
    flash(request, "ok" if not res["failed"] else "warn", msg)
    return back("/coder?tab=review")


@router.post("/coder/analyze-all", dependencies=[Depends(verify_csrf)])
def coder_analyze_all(request: Request, db: Session = Depends(get_db), model: str = Form(""), skill: str = Form("")):
    use_model = model.strip() or S.get(db, "coder_model", "")
    if not use_model:
        flash(request, "error", "Pehle ek AI model chuno.")
        return back("/coder?tab=review")
    use_skill = _use_skill(db, skill)
    S.set_value(db, "coder_model", use_model)
    res = CODER.analyze_all(db, use_model, use_skill)
    msg = f"Sab agents dekh liye ({CODER.SKILLS[use_skill]['label']}): {res['created']} sujhaav mile."
    if res["failed"]:
        msg += " Ye nahi ho paye: " + ", ".join(res["failed"])
    flash(request, "ok" if not res["failed"] else "warn", msg)
    return back("/coder?tab=review")


@router.post("/coder/recommend-all", dependencies=[Depends(verify_csrf)])
def coder_recommend_all(request: Request, db: Session = Depends(get_db), model: str = Form("")):
    """v24.9 'AI Recommends' button: a project-wide gap analysis across EVERY agent, always under the dedicated
    'complete' lens - regardless of whatever skill happens to be selected for ordinary per-agent analysis."""
    use_model = model.strip() or S.get(db, "coder_model", "")
    if not use_model:
        flash(request, "error", "Pehle ek AI model chuno.")
        return back("/coder?tab=review")
    S.set_value(db, "coder_model", use_model)
    res = CODER.analyze_all(db, use_model, "complete")
    msg = f"AI Recommends (poore project ka gap-analysis): {res['created']} sujhaav mile."
    if res["failed"]:
        msg += " Ye nahi ho paye: " + ", ".join(res["failed"])
    flash(request, "ok" if not res["failed"] else "warn", msg)
    return back("/coder?tab=review")


@router.post("/coder/custom-task", dependencies=[Depends(verify_csrf)])
def coder_custom_task(request: Request, db: Session = Depends(get_db), model: str = Form(""), task: str = Form(""), agent: str = Form("")):
    """v24.9: the owner's own free-text instruction ('is feature ko add karo'), run against one chosen agent or
    every agent ('agent' left blank), through the exact same tools + Accept/Reject safety pipeline as a canned
    skill lens."""
    use_model = model.strip() or S.get(db, "coder_model", "")
    if not use_model:
        flash(request, "error", "Pehle ek AI model chuno.")
        return back("/coder?tab=review")
    S.set_value(db, "coder_model", use_model)
    task = task.strip()
    if not task:
        flash(request, "error", "Pehle apna kaam/task likho.")
        return back("/coder?tab=review")
    if not agent:
        res = CODER.analyze_custom_all(db, use_model, task)
        msg = f"Apna kaam (sabhi agents se karwaya): {res['created']} sujhaav mile."
        if res["failed"]:
            msg += " Ye nahi ho paye: " + ", ".join(res["failed"])
        flash(request, "ok" if not res["failed"] else "warn", msg)
    else:
        if agent not in A.AGENTS:
            raise HTTPException(404, "Unknown agent")
        res = CODER.analyze_custom(db, agent, use_model, task)
        if not res["ok"]:
            flash(request, "error", res["error"])
        elif res["created"] == 0:
            flash(request, "ok", f"{A.AGENTS[agent]['name']}: AI ko iss kaam se kuch nahi mila (ya jawab samajh nahi aaya).")
        else:
            flash(request, "ok", f"{A.AGENTS[agent]['name']}: {res['created']} sujhaav mile (apna kaam).")
    return back("/coder?tab=review")


@router.post("/coder/accept/{sid}", dependencies=[Depends(verify_csrf)])
def coder_accept(sid: int, request: Request, db: Session = Depends(get_db), next: str = Form("/coder?tab=review")):
    """Shared by the Review tab's full suggestion list AND the IDE tab's inline per-file suggestion box (which
    posts next=/coder so the owner lands back in the IDE, not bounced to the Review tab)."""
    res = CODER.accept(db, request.app.state.cfg, sid)
    if res["ok"]:
        flash(request, "ok" if "false" != S.get(db, "coder_last_test_ok", "") else "warn",
              "Code file mein likh diya. Test result: " + (res.get("test_summary") or "chalaya nahi"))
    else:
        flash(request, "error", res["error"])
    return back(next)


@router.post("/coder/reject/{sid}", dependencies=[Depends(verify_csrf)])
def coder_reject(sid: int, request: Request, db: Session = Depends(get_db), next: str = Form("/coder?tab=review")):
    res = CODER.reject(db, sid)
    flash(request, "ok" if res["ok"] else "error", "Reject kar diya, kuch badla nahi." if res["ok"] else res["error"])
    return back(next)


@router.post("/coder/accept-all", dependencies=[Depends(verify_csrf)])
def coder_accept_all(request: Request, db: Session = Depends(get_db), agent: str = Form("")):
    res = CODER.accept_all(db, request.app.state.cfg, agent)
    flash(request, "ok" if res["failed"] == 0 else "warn",
          f"{res['applied']} suggestion(s) likh di, {res['failed']} fail hui. Test: {res['test_summary'] or 'chalaya nahi'}")
    return back("/coder?tab=review")


@router.post("/coder/undo/{sid}", dependencies=[Depends(verify_csrf)])
def coder_undo(sid: int, request: Request, db: Session = Depends(get_db)):
    res = CODER.undo(db, request.app.state.cfg, sid)
    flash(request, "ok" if res["ok"] else "error", ("Wapas kar diya. Test: " + (res.get("test_summary") or "chalaya nahi")) if res["ok"] else res["error"])
    return back("/coder?tab=review")


@router.post("/coder/bulk", dependencies=[Depends(verify_csrf)])
def coder_bulk(request: Request, db: Session = Depends(get_db), action: str = Form("accept"), ids: list[int] = Form([])):
    """Accept or reject only the suggestions ticked on the Review tab."""
    res = CODER.bulk(db, request.app.state.cfg, ids, "reject" if action == "reject" else "accept")
    if not res["ok"]:
        flash(request, "error", res["error"])
    elif action == "reject":
        flash(request, "ok", f"{res['done']} suggestion reject kar di, kuch badla nahi.")
    else:
        flash(request, "ok" if not res["failed"] else "warn", f"{res['done']} suggestion likh di, {res['failed']} fail hui. Test: {res['test_summary'] or 'chalaya nahi'}")
    return back("/coder?tab=review")


@router.get("/coder/export")
def coder_export(status: str = "", db: Session = Depends(get_db)):
    """All suggestions as a Markdown report to download / hand to any AI."""
    text = CODER.export_markdown(db, status if status in ("pending", "applied", "rejected", "failed", "undone", "note", "reverted") else "")
    return Response(text, media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="coder-suggestions.md"', "Cache-Control": "no-store"})


@router.post("/coder/push-live", dependencies=[Depends(verify_csrf)])
def coder_push_live(request: Request, db: Session = Depends(get_db), confirm: str = Form("")):
    res = CODER.push_live(db, confirm_despite_failing_tests=confirm in ("1", "true", "on", "yes"))
    if res["ok"]:
        flash(request, "ok", res["note"])
    elif res.get("needs_confirm"):
        flash(request, "warn", res["error"])
    else:
        flash(request, "error", res["error"])
    return back("/coder?tab=review")
