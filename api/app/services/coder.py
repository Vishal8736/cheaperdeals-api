"""AI Coder Agents (v24.7, agentic tools + skills since v24.8, project-wide "AI Recommends" + custom tasks since
v24.9): the project's own connected AI model reviews the project's OWN existing agents (Order Intake, POD, Ebook,
Traffic, Support...) one at a time, under a chosen review SKILL (lens), with real TOOLS to explore the whole
project on its own (read any allowed file, search the project, see the module map) - and may suggest concrete
code fixes.

v24.9 adds two things on top of the same pipeline, nothing new in the safety model:
  * "AI Recommends" - a dedicated SKILLS lens ('complete') run across EVERY registered agent in one click
    (analyze_all), asking each one "what's missing/incomplete here, and what code completes it" instead of
    hunting for bugs - a project-wide gap analysis, not a different mechanism.
  * Custom task - analyze_custom / analyze_custom_all let the owner type their OWN instruction in plain words
    ("is feature ko add karo") instead of picking a canned skill, run against one agent or all of them; the same
    tools, the same Accept/Reject/backup/test pipeline below apply unchanged.

"MCP", honestly: real MCP means talking to a SEPARATE server process over its own protocol; this project has no
such server to talk to, so that is not what is built here. What's built is the same underlying idea MCP is FOR -
giving the model real tools instead of a fixed slice of text - using the plain OpenAI-style "tools"/"tool_calls"
format the connected custom provider already speaks (assistant.call_agentic). If a specific MCP server is ever
wanted, that is a different, separate piece of work (an MCP client/transport), not a relabeling of this.

Safety rules, by design, not as an afterthought:
  * The AI only ever SUGGESTS. A suggestion is just a database row until a person clicks Accept/Accept All.
  * Nothing is applied on Reject.
  * Before a suggestion is written to a real file, its `find_text` must match the file's CURRENT content
    byte-for-byte and EXACTLY ONCE (same rule this assistant itself uses when editing a file). If the file
    changed since analysis (someone else's patch, a manual edit...), the apply fails safely with a plain
    message instead of guessing or corrupting the file.
  * A backup is taken (ops.backup_now) before any suggestion is applied.
  * The full pytest suite runs right after applying, and its result is always shown. Per the owner's explicit
    choice this does not BLOCK the local file write - but a FAILING test suite DOES require one extra explicit
    confirmation before "push to live" (push_live), because that step leaves this computer and can affect a
    real, running, customer-facing business. That one extra click is the only thing this module adds beyond
    exactly what was asked for.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from datetime import datetime

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import CodeSuggestion
from . import agents as A
from . import assistant as AI
from . import codeaccess
from . import gitpush
from . import hostcli
from . import ide
from . import ops as OPS
from . import settings_service as S

log = logging.getLogger("cheapedeal.coder")

MAX_SUGGESTIONS_PER_RUN = 6
MAX_FIND_CHARS = 8000
MAX_TOOL_STEPS = 6
TEST_TIMEOUT = 600

# v24.8: review lenses ("multiple specialised agents on the same code", the same idea as this assistant's own
# subagents - a different, focused system prompt per pass, not a different underlying model).
SKILLS = {
    "bug": {"label": "Bug Dhoondo", "focus": "Find concrete bugs, missed error handling, or edge cases that could lose money, crash, or behave wrong. Ignore style nitpicks."},
    "security": {"label": "Security Jaanch", "focus": "Look ONLY for security problems: injection, auth/session bypass, secret/key leaks, unsafe input handling, anything touching money or payments. Ignore unrelated bugs or style."},
    "perf": {"label": "Speed/Performance", "focus": "Look ONLY for real performance problems: repeated/unnecessary work, slow loops over something that could be done once, blocking calls in a hot path. Do not suggest a change unless it is a genuine, worthwhile win. Ignore unrelated bugs or style."},
    "tests": {"label": "Missing Tests Likho", "focus": "Do not propose changes to the agent's own source files. Instead find ONE realistic gap in the project's EXISTING test suite for this agent (an edge case nothing tests today) and propose ONE new pytest test as a fix, targeting a real existing test file."},
    "simplify": {"label": "Code Saral Karo", "focus": "Find code that is needlessly complex or duplicated and propose a SIMPLER equivalent with the EXACT SAME behaviour - never change what it does, only how clearly it is written. Skip anything risky to simplify."},
    "explain": {"label": "Sirf Samjhao (code badlega nahi)", "focus": "Do NOT call suggest_fix at all, however much you explore. Instead, once you understand this agent, give your final answer as plain text (not a tool call): 4 to 8 short bullet points in simple Hinglish explaining how this agent works end-to-end and where its weakest points are conceptually, written for someone completely new to programming."},
    # v24.9: "AI Recommends" button - a dedicated whole-project GAP lens, not a bug hunt. Looks for what is missing
    # or half-built for this agent to do its job well, not just what is already broken.
    "complete": {"label": "AI Recommends (poora project dekho)", "focus": "Do not just look for bugs. Look at what this agent is SUPPOSED to do (its stated purpose) versus what it actually does today, using your tools to explore related files as needed. Identify real GAPS: a missing safety check, an edge case nothing handles yet, a half-built piece of its own job, something the project's non-programmer owner would clearly want here but that was never built. For each real, concrete gap you find, propose the code that completes it via suggest_fix, with a plain-language reason. If this agent's area already looks complete and solid, it is completely fine to suggest nothing - never invent a gap just to have something to say."},
}
TEAM_SKILLS = ("bug", "security", "perf")  # the "Team Review" button: a few lenses on the same agent in one click
CUSTOM_LABEL = "Apna Kaam (Custom Task)"  # v24.9: shown instead of a SKILLS label when the owner typed their own instruction

SYSTEM = """You are a careful senior Python/FastAPI code reviewer looking at ONE part of an existing, real, self-hosted
dropshipping/e-commerce automation project ("AIO Autonomous Business Framework"), owned by a non-programmer who cannot judge subtle code by
himself.

AGENT UNDER REVIEW: {agent_name}
WHAT IT DOES: {agent_does}
REVIEW LENS FOR THIS PASS (stay inside it): {skill_focus}

You have TOOLS to explore the whole project as much as you need - project_map (one line per file), read_file (one
file's full current content), search_project (keyword search across the whole project). There is no limit on how
many times you may call them; use them to actually understand this agent and whatever else it depends on, not just
the files you are handed first. When you find a real, worthwhile fix, call suggest_fix with the EXACT existing lines
to replace (copied character-for-character from what read_file showed you, including indentation - this must match
the live file exactly once) and the new lines to put in their place. Call it once per real fix; it is fine to call
it zero times if nothing is worth changing. If your provider does not support tool calls at all, instead give your
final answer as ONLY a JSON array of the same shape: [{{"file":..., "why":..., "find":..., "replace":...}}] (or []).
Never name a file you were not shown via a tool. Never include real secrets (there should be none in this code).
This code may run a real business with real customers and real money - be conservative, and never go outside the
review lens above.
"""

TOOLS = [
    {"type": "function", "function": {"name": "project_map", "description": "Poore project ka ek-line-per-file naksha dekho (kaunsi file kis kaam ke liye hai).",
                                       "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "read_file", "description": "Ek allowed project file ka poora, current code padho.",
                                       "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "project-relative path, e.g. api/app/services/pod_agent.py"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "search_project", "description": "Poore project mein keyword/phrase se related jagah dhoondo.",
                                       "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "suggest_fix", "description": "Ek concrete code fix save karo. Jab tak ye tool call nahi hoga, koi sujhaav kahin save nahi hota.",
                                       "parameters": {"type": "object", "properties": {
                                           "file": {"type": "string", "description": "project-relative path, exactly as read_file showed it"},
                                           "why": {"type": "string", "description": "one short plain sentence, for a non-programmer"},
                                           "find": {"type": "string", "description": "exact existing lines to replace, copied character-for-character"},
                                           "replace": {"type": "string", "description": "the new lines"}},
                                           "required": ["file", "why", "find", "replace"]}}},
]


def candidate_files(agent_key: str, limit: int = 3) -> list[str]:
    """The handful of project files most relevant to one agent - a STARTING HINT given to the model, not a limit: with
    tool-calling the model may read_file/search_project anywhere else in the project it decides it needs to."""
    a = A.AGENTS.get(agent_key)
    if not a:
        return []
    hits = codeaccess.search(f"{a['name']} {a['does']}", limit=limit)
    out: list[str] = []
    for h in hits:
        if h["file"] not in out:
            out.append(h["file"])
    return out


def _extract_json_array(text: str) -> list:
    text = (text or "").strip()
    try:
        v = json.loads(text)
        if isinstance(v, list):
            return v
    except ValueError:
        pass
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            v = json.loads(text[start:end + 1])
            if isinstance(v, list):
                return v
        except ValueError:
            pass
    return []


def _make_executor(found: list[dict]):
    """The only tool_calls this project will actually run: read-only project access, plus one that records a
    suggestion (nothing more - no file write, no shell, no network - happens from inside this loop)."""
    def run(name: str, args: dict) -> str:
        if name == "project_map":
            return codeaccess.outline()
        if name == "read_file":
            path = str(args.get("path", "")).strip().replace("\\", "/").lstrip("/")
            text = codeaccess.read_full(path)
            return text if text else f"'{path}' padh nahi paya (allowed nahi hai, ya file hi nahi hai)."
        if name == "search_project":
            hits = codeaccess.search(str(args.get("query", "")), limit=5)
            return "\n\n".join(f"--- {h['file']} (line {h['line']}) ---\n{h['text']}" for h in hits) or "Kuch nahi mila."
        if name == "suggest_fix":
            if len(found) >= MAX_SUGGESTIONS_PER_RUN:
                return "Is run ke liye itne sujhaav kaafi hain - aage suggest_fix mat karo."
            file = str(args.get("file", "")).strip().replace("\\", "/").lstrip("/")
            find, replace = str(args.get("find", ""))[:MAX_FIND_CHARS], str(args.get("replace", ""))[:MAX_FIND_CHARS]
            why = str(args.get("why", ""))[:500]
            if not file or not codeaccess.allowed(file) or not find.strip():
                return "Save nahi hua: file allowed nahi hai ya 'find' khali hai."
            live = codeaccess.read_full(file)
            found.append({"file": file, "why": why, "find": find, "replace": replace, "match_ok": live.count(find) == 1})
            return "Save ho gaya."
        return f"Unknown tool: {name}"
    return run


def analyze(db: Session, agent_key: str, model: str, skill: str = "bug", custom_focus: str = "") -> dict:
    """One AI look at one agent, under one review lens, with real project-wide tools. Writes pending CodeSuggestion
    rows (or, for the 'explain' lens, one read-only 'note' row with no file). Never changes any real file.

    v24.9: `custom_focus`, when given, is the owner's OWN free-text instruction ("is feature ko add karo", "yeh
    fix karo") used in place of a canned SKILLS lens - same tools, same safety pipeline, just a different focus
    text. The suggestion is stored under skill="custom" (CUSTOM_LABEL), not one of the SKILLS keys."""
    a = A.AGENTS.get(agent_key)
    if not a:
        return {"ok": False, "error": "Unknown agent", "created": 0}
    if custom_focus.strip():
        sk = {"label": CUSTOM_LABEL, "focus": custom_focus.strip()}
        skill = "custom"
    else:
        sk = SKILLS.get(skill) or SKILLS["bug"]
        skill = skill if skill in SKILLS else "bug"
    c = AI.config(db)
    if not model or not AI.configured(db):
        return {"ok": False, "error": "Pehle AI Models page par Base URL + API key + model bharo, phir yahan ek model chuno.", "created": 0}
    hints = candidate_files(agent_key)
    system = SYSTEM.format(agent_name=a["name"], agent_does=a["does"], skill_focus=sk["focus"])
    message = (f"Is agent ('{a['name']}') ko iski is review lens ke hisaab se poore project ke context mein dekho. "
               f"Shuru karne ke liye ye files kaam aa sakti hain (project_map/search_project se aur bhi dhoondh sakte ho): {', '.join(hints) or '(koi hint nahi mili, project_map se shuru karo)'}.")
    found: list[dict] = []
    try:
        final_text, steps = AI.call_agentic(c, model, system, message, TOOLS, _make_executor(found), max_steps=MAX_TOOL_STEPS)
    except AI.AIError as e:
        return {"ok": False, "error": f"AI se jawab nahi aaya: {e}", "created": 0}
    now = utcnow()
    steps_json = json.dumps(steps)[:4000]
    if skill == "explain":
        note = (final_text or "").strip() or "AI ne is baar kuch nahi likha."
        db.add(CodeSuggestion(agent=agent_key, skill=skill, model=model, file="", why=note[:4000], status="note",
                               steps=steps_json, created_at=now))
        db.commit()
        return {"ok": True, "error": "", "created": 1}
    if not found and final_text:  # provider had no tool support: fall back to the old end-of-reply JSON array
        for it in _extract_json_array(final_text):
            if not isinstance(it, dict):
                continue
            file = str(it.get("file") or "").strip().replace("\\", "/").lstrip("/")
            find, replace = str(it.get("find") or ""), str(it.get("replace") or "")
            if file and codeaccess.allowed(file) and find.strip():
                live = codeaccess.read_full(file)
                found.append({"file": file, "why": str(it.get("why") or "")[:500], "find": find[:MAX_FIND_CHARS],
                               "replace": replace[:MAX_FIND_CHARS], "match_ok": live.count(find) == 1})
    created = 0
    for it in found[:MAX_SUGGESTIONS_PER_RUN]:
        db.add(CodeSuggestion(agent=agent_key, skill=skill, model=model, file=it["file"], why=it["why"],
                               find_text=it["find"], replace_text=it["replace"], match_ok=it["match_ok"],
                               status="pending", steps=steps_json, created_at=now))
        created += 1
    db.commit()
    return {"ok": True, "error": "", "created": created, "raw_empty": created == 0 and not found}


def team_review(db: Session, agent_key: str, model: str) -> dict:
    """'Multiple agents' on one piece of code in one click: run a few of the strongest lenses (bug/security/perf)
    back to back on the same project-agent."""
    total, failed = 0, []
    for sk in TEAM_SKILLS:
        res = analyze(db, agent_key, model, sk)
        if res["ok"]:
            total += res["created"]
        else:
            failed.append(SKILLS[sk]["label"])
    return {"ok": True, "created": total, "failed": failed}


def analyze_all(db: Session, model: str, skill: str = "bug") -> dict:
    """Runs analyze() for EVERY registered project agent under one lens. Shared by the ordinary "Sab agents analyze
    karo" button (whatever skill is currently chosen) and the v24.9 "AI Recommends" button (which always pins
    skill='complete', regardless of whatever lens happens to be selected for ordinary analysis)."""
    total, failed = 0, []
    for key in A.AGENTS:
        try:
            res = analyze(db, key, model, skill)
            if res["ok"]:
                total += res["created"]
            else:
                failed.append(A.AGENTS[key]["name"])
        except Exception:  # one agent's analysis must not stop the rest
            db.rollback()
            failed.append(A.AGENTS[key]["name"])
    return {"ok": True, "created": total, "failed": failed}


def analyze_custom(db: Session, agent_key: str, model: str, task: str) -> dict:
    """v24.9: a free-form instruction from the owner ('ye feature add karo', 'ye bug fix karo') run against ONE
    project agent, through the exact same tool-calling + safety pipeline as a canned skill lens - the owner's own
    words become the review focus instead of a fixed one."""
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "Pehle apna kaam/task likho.", "created": 0}
    return analyze(db, agent_key, model, custom_focus=task[:2000])


def analyze_custom_all(db: Session, model: str, task: str) -> dict:
    """Same as analyze_custom, but run against EVERY project agent one by one - "is kaam ko sabhi agents se
    karwao", for a task that isn't obviously scoped to just one area of the project."""
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "Pehle apna kaam/task likho.", "created": 0, "failed": []}
    total, failed = 0, []
    for key in A.AGENTS:
        try:
            res = analyze(db, key, model, custom_focus=task[:2000])
            if res["ok"]:
                total += res["created"]
            else:
                failed.append(A.AGENTS[key]["name"])
        except Exception:
            db.rollback()
            failed.append(A.AGENTS[key]["name"])
    return {"ok": True, "created": total, "failed": failed}


# ---- applying (write to the real file) ------------------------------------------------------
def _apply_file(suggestion: CodeSuggestion) -> tuple[bool, str]:
    rel = suggestion.file
    if not codeaccess.allowed(rel):
        return False, "Ye file allowed list mein nahi hai (shayad secret/data file)."
    path = codeaccess.ROOT / rel
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False, "File padh nahi paya (mil nahi rahi)."
    n = text.count(suggestion.find_text)
    if n != 1:
        return False, ("File badal chuki hai: suggested code ab file mein nahi milta. Phir se analyze karo." if n == 0
                        else "Suggested code file mein ek se zyada jagah milta hai - safety ke liye apply nahi kiya. Phir se analyze karo.")
    new_text = text.replace(suggestion.find_text, suggestion.replace_text, 1)
    try:
        path.write_text(new_text, encoding="utf-8")
    except OSError as e:
        return False, f"File likh nahi paya: {e}"
    return True, "Likh diya."


def pending_by_file(db: Session) -> dict:
    """v24.13: {file: [{id, why, find, replace, agent, skill}, ...]} for every PENDING suggestion that targets a
    real file (skips 'note' rows, which have no file), keyed by file path - used by the IDE tab to flag a file in
    the tree and to highlight the exact matching text inline when that file is open for manual editing."""
    out: dict[str, list[dict]] = {}
    for s in db.query(CodeSuggestion).filter(CodeSuggestion.status == "pending", CodeSuggestion.file != "").order_by(CodeSuggestion.id).all():
        label = CUSTOM_LABEL if s.skill == "custom" else SKILLS.get(s.skill, {}).get("label", s.skill)
        out.setdefault(s.file, []).append({"id": s.id, "why": s.why, "find": s.find_text, "replace": s.replace_text,
                                            "agent": A.AGENTS.get(s.agent, {}).get("name", s.agent), "skill": label})
    return out


def run_tests_and_record(db: Session) -> dict:
    """v24.13: runs the test suite and records the result under the SAME settings keys accept()/accept_all() use,
    so the push_live gate reflects the truth regardless of whether the latest change came from an AI-accepted
    patch or the owner's own manual edit in the IDE tab."""
    t = run_tests()
    S.set_value(db, "coder_last_test_ok", "true" if t["ok"] else "false")
    S.set_value(db, "coder_last_test_at", utcnow().isoformat())
    db.commit()
    return t


def run_tests(timeout: int = TEST_TIMEOUT) -> dict:
    """Runs the project's own pytest suite and returns a short, honest summary. Never raises."""
    root = codeaccess.ROOT
    t0 = time.monotonic()
    try:
        p = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=str(root), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": None, "passed": 0, "failed": 0, "summary": f"Test suite {timeout}s mein khatam nahi hua (timeout)."}
    except OSError as e:
        return {"ok": None, "passed": 0, "failed": 0, "summary": f"Test suite chala nahi paya: {e}"}
    out = (p.stdout or "") + "\n" + (p.stderr or "")
    mp, mf = re.search(r"(\d+)\s+passed", out), re.search(r"(\d+)\s+failed", out)
    passed, failed = int(mp.group(1)) if mp else 0, int(mf.group(1)) if mf else 0
    tail = next((ln.strip() for ln in reversed(out.strip().splitlines()) if ln.strip()), "")
    took = time.monotonic() - t0
    ok = p.returncode == 0
    summary = (f"{passed} pass, {failed} fail ({took:.0f}s). " if (mp or mf) else "") + tail[:280]
    return {"ok": ok, "passed": passed, "failed": failed, "summary": summary.strip()}


# ---- v24.14: the IDE tab's "jaise Claude Code" chat - a free-form prompt writes real files IMMEDIATELY (no
# Accept click), with its own, different safety net: one test run per chat turn, and an auto-revert of every
# file that turn touched if (and only if) that run comes back with an EXPLICIT failure. This never changes, and
# is never used by, the Accept/Accept-All/push_live pipeline above - that pipeline's own, deliberately non-
# reverting behaviour (a human's final judgment always wins there) is untouched.
CHAT_MAX_STEPS = 10

CHAT_SYSTEM = """Tum is poore project ("AIO Autonomous Business Framework", ek real self-hosted dropshipping/business
automation app) ke ek coding assistant ho - bilkul Claude Code jaisa: owner (ek non-programmer) jo bhi prompt mein
maange, tumhe seedha real project files mein likh kar karna hai. Koi "Accept" click nahi hoga - jo bhi tum file
mein likhoge woh FORAN LIVE ho jaayega.

Tumhare paas TOOLS hain: project_map (poore project ka naksha), read_file (kisi bhi allowed file ka poora current
content), search_project (keyword se dhoondo), edit_file (kisi EXISTING file ke kuch EXACT lines ko naye lines se
badlo), aur create_file (ek bilkul NAYI file banao, poora content ek saath).

ZAROORI NIYAM:
1. Kisi bhi file ko edit karne se PEHLE hamesha read_file se uska CURRENT content padho - kabhi bhi yaad se ya
   guess karke 'find' mat likho, kyunki edit_file sirf tabhi kaam karega jab tumhara 'find' text us file ke
   current content se CHARACTER-FOR-CHARACTER, bilkul EK HI jagah match kare.
2. Ek baar mein chhote, saaf, samajh-mein-aane-wale changes karo - poori file dobara mat likho jab tak user ne
   khud na kaha ho; edit_file ke 'find'/'replace' ko jitna chhota ho sake utna rakho.
3. create_file sirf tab use karo jab file sach mein abhi exist NAHI karti - uska parent folder project mein
   pehle se hona chahiye (koi nayi folder apne aap nahi banti).
4. Kabhi bhi real secret (API key, password, token) file mein mat likho - agar kahin dikhe to use chhuo mat.
5. Project ek real business chala sakta hai (real paise, real customers) - conservative raho, risky ya
   destructive badlav (jaise data delete karne wala code, ya payment/security logic ko kamzor karna) mat karo
   bina bahut pakka hue ki user ne yahi maanga hai.
6. Jo kaam poora kar paye wahi karo - agar prompt adhura/confusing hai to apna best guess lagao aur jawab mein
   saaf batao ki kya samjha aur kya kiya (ya kyun kuch nahi kiya).
7. Jab tumhara kaam ho jaaye, ek chhota, saaf Hinglish jawab do (plain text, tool call nahi) jisme ho: kya
   badla/banaya, kyun, aur agar kuch adhura chhoda to woh bhi bata do. Ye jawab seedha owner ko dikhega.

Tumhe pata hai ki har baar tumhara pura turn khatam hone ke baad project ka poora test suite apne aap chalta hai -
agar woh FAIL hota hai to is turn ke SAARE file-changes apne aap purane jaise wapas kar diye jaate hain (tumhara
likha hua kuch bhi nahi bachega), isliye koi bhi change karne se pehle sochkar karo, lekin iska matlab ye nahi ki
tum darr kar kuch mat karo - bas sahi aur safe kaam karo.
"""

CHAT_TOOLS = TOOLS[:3] + [  # project_map, read_file, search_project - same read-only tools as the review pipeline
    {"type": "function", "function": {"name": "edit_file", "description": "Ek existing allowed file ke kuch EXACT lines ko naye lines se badlo - file FORAN, seedha disk par save hoti hai (koi Accept click nahi).",
                                       "parameters": {"type": "object", "properties": {
                                           "file": {"type": "string", "description": "project-relative path, exactly as read_file showed it"},
                                           "why": {"type": "string", "description": "one short plain sentence, for a non-programmer"},
                                           "find": {"type": "string", "description": "exact existing lines to replace, copied character-for-character from read_file's output"},
                                           "replace": {"type": "string", "description": "the new lines"}},
                                           "required": ["file", "why", "find", "replace"]}}},
    {"type": "function", "function": {"name": "create_file", "description": "Ek bilkul NAYI allowed file banao (jo abhi exist nahi karti) poore content ke saath - parent folder pehle se project mein hona chahiye. File FORAN disk par ban jaati hai.",
                                       "parameters": {"type": "object", "properties": {
                                           "file": {"type": "string", "description": "project-relative path for the new file"},
                                           "why": {"type": "string", "description": "one short plain sentence, for a non-programmer"},
                                           "content": {"type": "string", "description": "the file's full content"}},
                                           "required": ["file", "why", "content"]}}},
]


def _make_chat_executor(changes: list[dict], orig: dict):
    """Like _make_executor above, but edit_file/create_file WRITE the real file immediately via services/ide.py's
    raw read/write/create (never codeaccess, which only ever hands the AI redacted TEXT for reading, and never
    writes at all). `orig` captures, the FIRST time each file is touched this turn, either its previous raw
    content (existing file) or None (the file did not exist before this turn) - chat_turn() uses this to revert
    every touched file if the post-turn test run explicitly fails."""
    def run(name: str, args: dict) -> str:
        if name == "project_map":
            return codeaccess.outline()
        if name == "read_file":
            path = str(args.get("path", "")).strip().replace("\\", "/").lstrip("/")
            text = codeaccess.read_full(path)
            return text if text else f"'{path}' padh nahi paya (allowed nahi hai, ya file hi nahi hai)."
        if name == "search_project":
            hits = codeaccess.search(str(args.get("query", "")), limit=5)
            return "\n\n".join(f"--- {h['file']} (line {h['line']}) ---\n{h['text']}" for h in hits) or "Kuch nahi mila."
        if name == "edit_file":
            file = str(args.get("file", "")).strip().replace("\\", "/").lstrip("/")
            why = str(args.get("why", ""))[:500]
            find, replace = str(args.get("find", ""))[:MAX_FIND_CHARS], str(args.get("replace", ""))[:MAX_FIND_CHARS]
            if not file or not codeaccess.allowed(file):
                msg = "Save nahi hua: file allowed nahi hai (shayad secret/binary/data file ya project ke bahar hai)."
                changes.append({"file": file or "?", "why": why, "find": find, "replace": replace, "status": "failed", "result": msg, "match_ok": False})
                return msg
            if not find.strip():
                msg = "Save nahi hua: 'find' khali hai."
                changes.append({"file": file, "why": why, "find": find, "replace": replace, "status": "failed", "result": msg, "match_ok": False})
                return msg
            ok, cur = ide.read(file)
            if not ok:
                changes.append({"file": file, "why": why, "find": find, "replace": replace, "status": "failed", "result": cur, "match_ok": False})
                return cur
            n = cur.count(find)
            if n != 1:
                msg = ("File mein ye 'find' text nahi milta - phir se read_file karo, shayad file badal chuki hai." if n == 0
                       else "Ye 'find' text file mein ek se zyada jagah milta hai - safety ke liye nahi likha, 'find' ko aur chhota/specific banao.")
                changes.append({"file": file, "why": why, "find": find, "replace": replace, "status": "failed", "result": msg, "match_ok": False})
                return msg
            if file not in orig:
                orig[file] = cur
            new_text = cur.replace(find, replace, 1)
            ok2, msg2 = ide.write(file, new_text)
            changes.append({"file": file, "why": why, "find": find, "replace": replace, "status": "applied" if ok2 else "failed", "result": msg2, "match_ok": True})
            return msg2
        if name == "create_file":
            file = str(args.get("file", "")).strip().replace("\\", "/").lstrip("/")
            why = str(args.get("why", ""))[:500]
            content = str(args.get("content", ""))
            if not file or not codeaccess.allowed(file):
                msg = "Save nahi hua: file allowed nahi hai (extension ya folder allowed list mein nahi hai)."
                changes.append({"file": file or "?", "why": why, "find": "", "replace": content[:MAX_FIND_CHARS], "status": "failed", "result": msg, "match_ok": False})
                return msg
            ok, msg = ide.create(file)
            if not ok:
                changes.append({"file": file, "why": why, "find": "", "replace": content[:MAX_FIND_CHARS], "status": "failed", "result": msg, "match_ok": False})
                return msg
            if file not in orig:
                orig[file] = None  # sentinel: didn't exist before this turn - revert means delete, not restore
            ok2, msg2 = ide.write(file, content)
            changes.append({"file": file, "why": why, "find": "", "replace": content[:MAX_FIND_CHARS], "status": "applied" if ok2 else "failed", "result": msg2, "match_ok": True})
            return msg2
        return f"Unknown tool: {name}"
    return run


def chat_turn(db: Session, cfg, model: str, message: str, history: list) -> dict:
    """v24.14: ONE turn of the IDE tab's "jaise Claude Code" chat - the owner's free-form prompt, with the same
    read-only tools analyze() uses (project_map/read_file/search_project) plus edit_file/create_file, which write
    the real project immediately (no Accept click, unlike every other path in this module).

    The safety trade this makes ON PURPOSE instead of the Accept-gated pipeline above: right after the AI's tool-
    calling turn ends, the project's own test suite is run exactly ONCE (run_tests()) - but only if this turn
    actually applied a write; a turn that only read/explored never pays that cost. If that run comes back with an
    EXPLICIT failure (`ok is False` - never on `ok is None`, which only means "inconclusive/timed out", not
    "broken", so it is treated as "can't tell" and never used to discard a change), every file this turn touched
    is restored to exactly what it held before the turn started (`orig`), and a file created this turn is deleted
    instead. So a turn either ends with working code, or with nothing changed at all. This is a DIFFERENT, MORE
    cautious net than accept()/accept_all() (which never auto-revert, by design, so a human's own final judgment
    always wins there) - it exists only because this path skips the click that makes not-reverting safe there.

    `history` is the last few {"role": "user"|"ai", "text": ...} turns the caller remembers (folded into the one
    `message` string call_agentic takes - it has no multi-turn message-list parameter), purely so the AI has
    conversational context; only this turn's own changes are ever written or recorded."""
    message = (message or "").strip()[:4000]
    if not message:
        return {"ok": False, "error": "Kuch likho pehle."}
    if not model or not AI.configured(db):
        return {"ok": False, "error": "Pehle AI Models page par Base URL + API key + model bharo, phir yahan ek model chuno."}
    c = AI.config(db)
    hist_lines = []
    for h in (history or [])[-8:]:
        if not isinstance(h, dict):
            continue
        role = "Tum" if h.get("role") == "user" else "AI"
        txt = str(h.get("text", "") or "")[:2000]
        if txt:
            hist_lines.append(f"{role}: {txt}")
    hist_text = "\n".join(hist_lines)
    full_message = (f"Pichli baatcheet (context ke liye):\n{hist_text}\n\nAb ye karo: {message}") if hist_text else f"Ab ye karo: {message}"
    changes: list[dict] = []
    orig: dict = {}
    try:
        final_text, steps = AI.call_agentic(c, model, CHAT_SYSTEM, full_message, CHAT_TOOLS, _make_chat_executor(changes, orig), max_steps=CHAT_MAX_STEPS)
    except AI.AIError as e:
        return {"ok": False, "error": f"AI se jawab nahi aaya: {e}"}
    now = utcnow()
    steps_json = json.dumps(steps)[:4000]
    applied_any = any(ch["status"] == "applied" for ch in changes)
    test_summary = ""
    reverted = False
    if applied_any:
        t = run_tests()
        test_summary = t["summary"]
        S.set_value(db, "coder_last_test_ok", "true" if t["ok"] else "false")
        S.set_value(db, "coder_last_test_at", now.isoformat())
        if t["ok"] is False:
            reverted = True
            for file, prev in orig.items():
                try:
                    if prev is None:
                        ide.delete(file)
                    else:
                        ide.write(file, prev)
                except Exception:
                    log.warning("coder chat_turn: revert failed for %s", file)
            codeaccess.files(refresh=True)
            for ch in changes:
                if ch["file"] in orig and ch["status"] == "applied":
                    ch["status"] = "reverted"
                    ch["result"] = (ch.get("result") or "").strip() + " Test fail hui, isliye wapas purana kar diya."
    for ch in changes:
        db.add(CodeSuggestion(agent="chat", skill="chat", model=model, file=ch["file"], why=ch["why"],
                               find_text=ch.get("find", ""), replace_text=ch.get("replace", ""),
                               match_ok=bool(ch.get("match_ok")), status=ch["status"], result=ch.get("result", ""),
                               test_summary=test_summary, steps=steps_json, created_at=now, applied_at=now))
    db.commit()
    reply = (final_text or "").strip()
    if not reply:
        reply = "Ho gaya - neeche changes dekho." if changes else "Samajh nahi aaya ki kya karna hai - thoda aur detail mein likho."
    return {"ok": True, "error": "", "reply": reply, "changes": changes, "test_summary": test_summary, "reverted": reverted}


def recent_chat_changes(db: Session, limit: int = 20) -> list:
    """v24.14: the IDE tab chat panel's own persistent history - the last `limit` file-changes the chat made
    (across all past turns), OLDEST first (so it reads top-to-bottom like a chat log), so a returning owner still
    sees what the chat did - including anything it auto-reverted - even after a page reload. Only each change's
    file-level effect is stored (via the same CodeSuggestion rows as the rest of this module, agent='chat'); the
    actual prompt/reply text is not persisted, same as every other analyze() call in this module."""
    rows = db.query(CodeSuggestion).filter(CodeSuggestion.agent == "chat").order_by(CodeSuggestion.id.desc()).limit(limit).all()
    return list(reversed(rows))


def accept(db: Session, cfg, suggestion_id: int, run_test: bool = True) -> dict:
    s = db.get(CodeSuggestion, suggestion_id)
    if not s or s.status != "pending":
        return {"ok": False, "error": "Suggestion nahi mili ya pehle hi decide ho chuki hai."}
    OPS.backup_now(cfg)
    ok, msg = _apply_file(s)
    s.status = "applied" if ok else "failed"
    s.result = msg
    s.applied_at = utcnow()
    if ok and run_test:
        t = run_tests()
        s.test_summary = t["summary"]
        S.set_value(db, "coder_last_test_ok", "true" if t["ok"] else "false")
        S.set_value(db, "coder_last_test_at", utcnow().isoformat())
    db.commit()
    return {"ok": ok, "error": "" if ok else msg, "test_summary": s.test_summary}


def reject(db: Session, suggestion_id: int) -> dict:
    s = db.get(CodeSuggestion, suggestion_id)
    if not s or s.status != "pending":
        return {"ok": False, "error": "Suggestion nahi mili ya pehle hi decide ho chuki hai."}
    s.status = "rejected"
    s.result = "Reject kiya gaya, kuch badla nahi."
    db.commit()
    return {"ok": True, "error": ""}


def accept_all(db: Session, cfg, agent_key: str = "") -> dict:
    """Backup ONCE, apply every pending suggestion (optionally only one agent's), then run the test suite ONCE."""
    q = db.query(CodeSuggestion).filter(CodeSuggestion.status == "pending")
    if agent_key:
        q = q.filter(CodeSuggestion.agent == agent_key)
    pending = q.order_by(CodeSuggestion.id).all()
    if not pending:
        return {"ok": True, "applied": 0, "failed": 0, "test_summary": ""}
    OPS.backup_now(cfg)
    applied = failed = 0
    for s in pending:
        ok, msg = _apply_file(s)
        s.status = "applied" if ok else "failed"
        s.result = msg
        s.applied_at = utcnow()
        applied += ok
        failed += not ok
    db.commit()
    t = run_tests()
    for s in pending:
        if s.status == "applied":
            s.test_summary = t["summary"]
    S.set_value(db, "coder_last_test_ok", "true" if t["ok"] else "false")
    S.set_value(db, "coder_last_test_at", utcnow().isoformat())
    db.commit()
    return {"ok": True, "applied": applied, "failed": failed, "test_summary": t["summary"]}


# ---- v24.40: the Review workbench (overview numbers, readable diff, undo, bulk actions, export) --------------------------
def stats(db: Session) -> dict:
    """Numbers for the overview cards: how many suggestions per status/skill/agent, applied today, last test and last push."""
    from sqlalchemy import func
    by_status = {k: int(v) for k, v in db.query(CodeSuggestion.status, func.count()).group_by(CodeSuggestion.status).all()}
    by_skill = {k: int(v) for k, v in db.query(CodeSuggestion.skill, func.count()).group_by(CodeSuggestion.skill).all()}
    by_agent = {k: int(v) for k, v in db.query(CodeSuggestion.agent, func.count()).filter(CodeSuggestion.status == "pending").group_by(CodeSuggestion.agent).all()}
    day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today = db.query(func.count(CodeSuggestion.id)).filter(CodeSuggestion.applied_at >= day, CodeSuggestion.status == "applied").scalar() or 0
    total = sum(by_status.values())
    decided = by_status.get("applied", 0) + by_status.get("rejected", 0) + by_status.get("undone", 0) + by_status.get("failed", 0)
    return {"total": total, "by_status": by_status, "by_skill": by_skill, "pending_by_agent": by_agent, "applied_today": int(today),
            "accept_rate": round(100 * by_status.get("applied", 0) / decided) if decided else None,
            "last_test_ok": S.get(db, "coder_last_test_ok", ""), "last_test_at": S.get(db, "coder_last_test_at", "")}


def diff_lines(find_text: str, replace_text: str, context: int = 3) -> list[tuple[str, str]]:
    """Unified diff as [(kind, text)] with kind in '+', '-', ' ', '@' - rendered (escaped) as a coloured diff on the Review tab."""
    import difflib
    a, b = (find_text or "").splitlines(), (replace_text or "").splitlines()
    out: list[tuple[str, str]] = []
    for ln in difflib.unified_diff(a, b, lineterm="", n=context):
        if ln.startswith(("---", "+++")):
            continue
        out.append(("@", ln) if ln.startswith("@@") else (ln[0], ln[1:]))
    return out


def undo(db: Session, cfg, suggestion_id: int, run_test: bool = True) -> dict:
    """Takes an APPLIED suggestion back out of the file. Same careful rule as applying: the new text must still be in the
    file exactly once (if the file changed since, it refuses instead of guessing). A backup is taken first."""
    s = db.get(CodeSuggestion, suggestion_id)
    if not s or s.status != "applied":
        return {"ok": False, "error": "Sirf 'Ho gaya' (applied) suggestion hi wapas ho sakti hai."}
    if not s.replace_text:
        return {"ok": False, "error": "Is fix ne code hata diya tha, isliye wapas rakhne ki jagah pakki nahi. Backup (Settings > Backup) se wapas lo."}
    if not codeaccess.allowed(s.file):
        return {"ok": False, "error": "Ye file allowed list mein nahi hai."}
    path = codeaccess.ROOT / s.file
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {"ok": False, "error": "File padh nahi paya (mil nahi rahi)."}
    n = text.count(s.replace_text)
    if n != 1:
        return {"ok": False, "error": "File badal chuki hai: ye fix ab file mein ek jagah saaf nahi milta, isliye wapas nahi kiya." if n == 0
                else "Ye code file mein ek se zyada jagah hai, safety ke liye wapas nahi kiya."}
    OPS.backup_now(cfg)
    try:
        path.write_text(text.replace(s.replace_text, s.find_text, 1), encoding="utf-8")
    except OSError as e:
        return {"ok": False, "error": f"File likh nahi paya: {e}"}
    s.status = "undone"
    s.result = "Wapas kar diya (undo): purana code file mein laut aaya."
    if run_test:
        t = run_tests()
        s.test_summary = t["summary"]
        S.set_value(db, "coder_last_test_ok", "true" if t["ok"] else "false")
        S.set_value(db, "coder_last_test_at", utcnow().isoformat())
    db.commit()
    return {"ok": True, "error": "", "test_summary": s.test_summary}


def bulk(db: Session, cfg, ids: list[int], action: str) -> dict:
    """Accept or reject exactly the chosen pending suggestions. Accept = ONE backup, apply each, ONE test run (like accept_all)."""
    rows = [s for s in db.query(CodeSuggestion).filter(CodeSuggestion.id.in_(ids or [0]), CodeSuggestion.status == "pending").order_by(CodeSuggestion.id).all()]
    if not rows:
        return {"ok": False, "done": 0, "failed": 0, "test_summary": "", "error": "Koi pending suggestion chuni nahi gayi."}
    if action == "reject":
        for s in rows:
            s.status, s.result = "rejected", "Reject kiya gaya, kuch badla nahi."
        db.commit()
        return {"ok": True, "done": len(rows), "failed": 0, "test_summary": "", "error": ""}
    OPS.backup_now(cfg)
    done = failed = 0
    for s in rows:
        ok, msg = _apply_file(s)
        s.status, s.result, s.applied_at = ("applied" if ok else "failed"), msg, utcnow()
        done += ok
        failed += not ok
    db.commit()
    summary = ""
    if done:
        t = run_tests()
        summary = t["summary"]
        for s in rows:
            if s.status == "applied":
                s.test_summary = summary
        S.set_value(db, "coder_last_test_ok", "true" if t["ok"] else "false")
        S.set_value(db, "coder_last_test_at", utcnow().isoformat())
        db.commit()
    return {"ok": True, "done": done, "failed": failed, "test_summary": summary, "error": ""}


def export_markdown(db: Session, status: str = "") -> str:
    """Every suggestion (optionally one status) as a Markdown report - readable by a person or any other AI."""
    q = db.query(CodeSuggestion).order_by(CodeSuggestion.id.desc())
    if status:
        q = q.filter(CodeSuggestion.status == status)
    rows = q.limit(500).all()
    st = stats(db)
    L = [f"# AI Coder Agents - suggestions ({utcnow():%Y-%m-%d %H:%M} UTC)", "",
         "Status: " + ", ".join(f"{k}={v}" for k, v in sorted(st["by_status"].items())) + f" | pichla test: {st['last_test_ok'] or 'chalaya nahi'}", ""]
    for s in rows:
        label = CUSTOM_LABEL if s.skill == "custom" else SKILLS.get(s.skill, {}).get("label", s.skill)
        L += [f"## #{s.id} [{s.status}] {A.AGENTS.get(s.agent, {}).get('name', s.agent)} - {label}", f"File: `{s.file or '(sirf jaankari)'}`  |  Model: {s.model}  |  {s.created_at:%Y-%m-%d %H:%M}", "", s.why.strip(), ""]
        if s.find_text or s.replace_text:
            L += ["```diff"] + [(t if k == "@" else k + t) for k, t in diff_lines(s.find_text, s.replace_text)] + ["```", ""]
        if s.result:
            L += [f"Result: {s.result}" + (f" | Test: {s.test_summary}" if s.test_summary else ""), ""]
    return "\n".join(L)


# ---- the one explicit, separate, riskier step: push accepted code to GitHub + Render --------
def push_live(db: Session, confirm_despite_failing_tests: bool = False) -> dict:
    """Pushes the WHOLE current project (not just the AI's changes) to GitHub, the same mechanism 'Update on Start'
    already uses, then asks Render to build it. This is a SEPARATE action from Accept on purpose: Accept writes to
    this computer's files; this one leaves the computer and can affect the live, customer-facing site. If the last
    test run (after an AI patch was applied) failed, it is refused unless confirmed explicitly - everything else
    about accepting a patch was asked to proceed even with failing tests; this one extra gate is only on the step
    that reaches the live business."""
    last_ok = S.get(db, "coder_last_test_ok", "")
    if last_ok == "false" and not confirm_despite_failing_tests:
        return {"ok": False, "needs_confirm": True,
                "error": "Pichla test run FAIL hua tha. Live par bhejne ke liye 'Haan, phir bhi bhejo' confirm karo."}
    repo = S.get(db, "host_repo", "")
    if not repo:
        return {"ok": False, "needs_confirm": False, "error": "GitHub repo abhi set nahi hai (pehle Website jodo / Start se banao)."}
    try:
        name = repo.rstrip("/").split("/")[-1]
        gitpush.publish(hostcli.github_token(), name, message="AI Coder Agents: accepted fixes")
        S.set_value(db, "host_pushed_hash", gitpush.fingerprint())
        db.commit()
    except (hostcli.CliError, gitpush.GitError) as e:
        return {"ok": False, "needs_confirm": False, "error": f"GitHub par bhejna fail hua: {e}"}
    note = "Naya code GitHub par bhej diya."
    sid = S.get(db, "host_render_service", "")
    if sid:
        try:
            hostcli.render_deploy(sid)
            note += " Render ko naya build banane ko bol diya hai (2-4 minute lagenge)."
        except hostcli.CliError as e:
            note += f" (Render ko seedha force-deploy karne mein dikkat: {e} - agar Render par auto-deploy ON hai to wo khud bhi GitHub push se build kar lega.)"
    else:
        note += " Render service ka ID save nahi hai: agar Render par auto-deploy ON hai to wo khud GitHub push se build kar lega; warna Render dashboard mein 'Manual Deploy' dabao."
    return {"ok": True, "needs_confirm": False, "error": "", "note": note}
