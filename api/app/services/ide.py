"""The owner's own manual code editor - the "real IDE" tab on /coder: browse the whole project in a file tree,
open any allowed file in a syntax-highlighted editor, edit it, and save it straight back to disk. v24.13.

This is a COMPLETELY SEPARATE path from the read-only AI view in codeaccess.py and from the AI's own suggest_fix
pipeline in services/coder.py:
  * codeaccess.py only ever opens files for reading, and only ever hands the AI REDACTED text (diag.redact) -
    exactly right for an AI that must never see or repeat a real secret, but WRONG for an editor: redacted text
    saved back to the file would silently replace real content with the word "REDACTED" and corrupt the file.
  * services/coder.py only ever writes a file when a human clicks Accept on one AI-proposed patch (an exact,
    narrow find/replace, verified to match the live file byte-for-byte first).
  * This module is the ONLY place in the project that writes an ARBITRARY, freely-typed file edit, and it is
    only ever reachable from an authenticated human's own form POST (routers/coder.py's /coder/file/save) -
    never from the AI's tool-calling loop, which has no access to anything in this file.

Same allow-list as the AI view either way (codeaccess.allowed/SKIP_DIRS/TEXT_EXT/MAX_FILE), so secrets, binaries,
databases and anything outside the project folder stay out of reach of the editor too - not because the owner
is untrusted, but because there is nothing useful to hand-edit there and it keeps one single list of "what this
project will ever open" to reason about.

Safety net for a free-hand edit (no narrow find/replace to verify here, unlike the AI path): before every save,
the file's CURRENT content is snapshotted to data/code_edits_backup/ (outside codeaccess's own file list, so it
never shows up in the tree or is itself editable) - the last few versions per file are kept, older ones pruned.
This is independent of, and in addition to, the AI-pipeline's own OPS.backup_now (that one is a DB backup; this
one is a source-file backup, because a manual edit has no AI-verified exact-match guard around it)."""
from __future__ import annotations

import logging
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import codeaccess

log = logging.getLogger("cheapedeal.ide")

KEEP_SNAPSHOTS = 5
TERMINAL_TIMEOUT = 300  # seconds - generous enough for a slow `pip install`, matches hostcli's own install timeouts
TERMINAL_MAX_OUTPUT = 60_000  # characters KEPT (from the end) - a runaway command's output must not balloon the response
LANG_BY_EXT = {  # editor syntax mode only - NOT a safety list, codeaccess.allowed() already decided what's reachable
    ".py": "python", ".html": "htmlmixed", ".htm": "htmlmixed", ".js": "javascript", ".css": "css",
    ".json": "javascript", ".yaml": "yaml", ".yml": "yaml", ".md": "markdown", ".toml": "toml",
    ".sh": "shell", ".bat": "shell", ".ini": "properties", ".cfg": "properties", ".conf": "properties",
}


def _safe_path(rel: str) -> Path | None:
    """The real, on-disk Path for an allowed project-relative path, or None (not allowed / tries to escape)."""
    rel = (rel or "").replace("\\", "/").lstrip("/")
    if not codeaccess.allowed(rel):
        return None
    f = (codeaccess.ROOT / rel).resolve()
    try:
        f.relative_to(codeaccess.ROOT.resolve())
    except ValueError:
        return None
    return f


def lang_for(rel: str) -> str:
    return LANG_BY_EXT.get(Path(rel).suffix.lower(), "")


def tree() -> dict:
    """The whole allowed file list (codeaccess.files()) folded into one nested {name, path, type, children} tree -
    folders before files, alphabetical within each. Small project (a few hundred files) so this is cheap to build
    on every /coder page load; codeaccess.files() itself is already cached for a minute."""
    root: dict = {"name": "", "path": "", "type": "dir", "children": {}}
    for rel in codeaccess.files():
        parts = rel.split("/")
        node = root
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            kids = node["children"]
            if part not in kids:
                kids[part] = {"name": part, "path": "/".join(parts[:i + 1]), "type": "file" if last else "dir", "children": {}}
            node = kids[part]

    def finish(n: dict) -> dict:
        out = {"name": n["name"], "path": n["path"], "type": n["type"]}
        if n["type"] == "dir":
            kids = sorted(n["children"].values(), key=lambda k: (k["type"] != "dir", k["name"].lower()))
            out["children"] = [finish(k) for k in kids]
        return out

    return finish(root)


def read(rel: str) -> tuple[bool, str]:
    """RAW (unredacted, exact) content of an allowed file, for the owner's own editor - never pass this to the AI."""
    f = _safe_path(rel)
    if f is None:
        return False, "Ye file allowed nahi hai (shayad secret/binary/data file ya project ke bahar hai)."
    if not f.is_file():
        return False, "File nahi mili."
    try:
        if f.stat().st_size > codeaccess.MAX_FILE:
            return False, "File bahut badi hai IDE mein kholne ke liye."
        return True, f.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return False, f"File padh nahi paya: {e}"


def _snapshot(rel: str, f: Path) -> None:
    """Best-effort pre-save copy of the file's current content, so a bad manual edit can be recovered by hand from
    data/code_edits_backup/. Never blocks or fails the save itself - if this fails, the save still goes ahead."""
    try:
        if not f.is_file():
            return
        d = codeaccess.ROOT / "data" / "code_edits_backup"
        d.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "__", rel)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")  # microseconds: two saves in the same second must not collide
        (d / f"{safe_name}.{stamp}.bak").write_bytes(f.read_bytes())
        olds = sorted(d.glob(f"{safe_name}.*.bak"))
        for old in olds[:-KEEP_SNAPSHOTS]:
            old.unlink(missing_ok=True)
    except OSError:
        log.warning("ide snapshot failed for %s (continuing with save)", rel)


def write(rel: str, content: str) -> tuple[bool, str]:
    """Saves the owner's own free-hand edit straight to an allowed, already-existing file, after snapshotting the
    file's previous content. Only ever reached from a logged-in human's form POST - see module docstring."""
    f = _safe_path(rel)
    if f is None:
        return False, "Ye file allowed nahi hai (shayad secret/binary/data file ya project ke bahar hai)."
    if not f.is_file():
        return False, "Ye file abhi exist nahi karti - pehle 'Nayi file' se banao."
    if len(content.encode("utf-8", errors="replace")) > codeaccess.MAX_FILE:
        return False, "Itna bada save nahi hoga (size limit se zyada)."
    _snapshot(rel, f)
    try:
        f.write_text(content, encoding="utf-8")
    except OSError as e:
        return False, f"Save nahi hua: {e}"
    return True, "Save ho gaya."


def create(rel: str) -> tuple[bool, str]:
    """A brand-new, empty allowed file - its PARENT folder must already exist (no new folders made implicitly, to
    keep the tree exactly what codeaccess already knows about)."""
    f = _safe_path(rel)
    if f is None:
        return False, "Ye path allowed nahi hai (extension ya folder allowed list mein nahi hai)."
    if f.exists():
        return False, "Ye file pehle se hai."
    if not f.parent.is_dir():
        return False, "Ye folder project mein nahi hai - pehle se maujood folder ke andar hi nayi file banao."
    try:
        f.write_text("", encoding="utf-8")
    except OSError as e:
        return False, f"Nayi file nahi ban paayi: {e}"
    codeaccess.files(refresh=True)
    return True, "Nayi file ban gayi."


def delete(rel: str) -> tuple[bool, str]:
    """Deletes an allowed file, after snapshotting its last content (so it can be restored by hand if needed)."""
    f = _safe_path(rel)
    if f is None:
        return False, "Ye file allowed nahi hai."
    if not f.is_file():
        return False, "File nahi mili."
    _snapshot(rel, f)
    try:
        f.unlink()
    except OSError as e:
        return False, f"Delete nahi hua: {e}"
    codeaccess.files(refresh=True)
    return True, "Delete ho gayi (pichla content data/code_edits_backup/ mein rakha hai)."


def run_command(cmd: str, timeout: int = TERMINAL_TIMEOUT) -> dict:
    """v24.19: the IDE tab's own "Terminal" panel - runs ONE shell command exactly as if the owner had opened a
    real terminal on this same computer and typed it himself, in the project folder (codeaccess.ROOT).

    Deliberately NOT sandboxed, and deliberately has NO command blocklist: a blocklist here would be security
    theatre, not security - the owner already has a real terminal to this exact machine (it's his own computer or
    his own hosting account), so this panel grants no capability he doesn't already have; it only saves him from
    alt-tabbing to a terminal window while he's in the IDE. It is exactly as powerful as a real terminal, on
    purpose, which is also why it must NEVER be reachable by anyone except the single logged-in account this
    whole app already assumes (routers/coder.py gates it behind the same require_login + verify_csrf as every
    other state-changing route here - nothing extra, because nothing extra would be honest about what this is).
    If this app is ever changed to serve more than one trusted account, this is the first thing that must change
    with it - see docs/ASSUMPTIONS.md's v24.19 entry.

    Nothing a command prints is ever saved to the database - the output lives only in the browser tab that ran
    it, so a command that happens to print a secret (an env var, a key file's content) doesn't leave a second
    copy sitting in a DB table on disk."""
    cmd = (cmd or "").strip()
    if not cmd:
        return {"ok": False, "code": None, "out": "(Koi command nahi likhi.)", "timed_out": False, "took": 0.0}
    root = codeaccess.ROOT
    t0 = time.monotonic()
    try:
        p = subprocess.run(cmd, shell=True, cwd=str(root), capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": None, "out": f"({timeout}s mein khatam nahi hui - command rok di gayi.)", "timed_out": True, "took": float(timeout)}
    except OSError as e:
        return {"ok": False, "code": None, "out": f"Command chala nahi payi: {e}", "timed_out": False, "took": time.monotonic() - t0}
    out = (p.stdout or "") + (p.stderr or "")
    if len(out) > TERMINAL_MAX_OUTPUT:
        out = "...(shuru ka output kaata gaya, bahut lamba tha)...\n" + out[-TERMINAL_MAX_OUTPUT:]
    return {"ok": p.returncode == 0, "code": p.returncode, "out": out, "timed_out": False, "took": time.monotonic() - t0}
