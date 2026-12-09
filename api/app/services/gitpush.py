"""Put this project's code on GitHub with just a token (GitHub REST API, no git program needed), so Render can build it."""
from __future__ import annotations

import base64
import re
import time
from pathlib import Path

import httpx

from . import shopcfg as C

API = "https://api.github.com"
ROOT = Path(__file__).resolve().parents[3]  # the project folder (has render.yaml and api/)
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", "venv", ".mypy_cache", "backups"}  # backups/ holds database copies: never upload
SKIP_NAMES = {"local.env", ".env"}
SKIP_SUFFIX = (".db", ".db-wal", ".db-shm", ".zip", ".pyc", ".log")
MAX_FILE = 2_000_000
SLEEP = time.sleep  # tests replace this


class GitError(Exception):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


SKIPPED: list[str] = []  # files that GitHub refused for lack of the token's `workflow` scope (filled by publish, read by Start for a warning)
WORKFLOW_DIR = ".github/workflows/"


def project_files() -> list[Path]:
    out = []
    for p in sorted(ROOT.rglob("*")):
        rel = p.relative_to(ROOT)
        if not p.is_file() or set(rel.parts) & SKIP_DIRS or p.name in SKIP_NAMES or p.name.endswith(SKIP_SUFFIX) or p.stat().st_size > MAX_FILE:
            continue
        out.append(p)
    return out


def fingerprint() -> str:
    """One short hash of every file we would upload: changes whenever the code changes, so Start knows the server is behind."""
    import hashlib
    h = hashlib.sha256()
    for p in project_files():
        h.update(p.relative_to(ROOT).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


RETRY_STATUS = (429, 500, 502, 503, 504)
TRIES = 4


def _token_ok(token: str) -> bool:
    """Is the token itself still accepted? (GET /user). A 401 on one big request while this answers 200 is a transient hiccup, not a bad login."""
    try:
        return C.client_long().get(API + "/user", headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}).status_code == 200
    except httpx.HTTPError:
        return False


def _call(token: str, method: str, path: str, **kw):
    """One GitHub call. A slow/flaky connection (timeout, reset) or a GitHub hiccup (502/503/429) is retried a few times with a growing pause;
    when it still fails the person gets a plain GitError instead of Start crashing with a raw `WriteTimeout` (v24.29).
    Every call here is safe to repeat (blobs/trees are content-addressed, the branch update is a forced set, an existing repo answers 422)."""
    last = ""
    for i in range(TRIES):
        try:
            r = C.client_long().request(method, API + path, headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, **kw)
        except httpx.TransportError as e:  # timeouts, connection reset, DNS ...
            last = f"{type(e).__name__}: {e}"[:120]
        else:
            if r.status_code == 401 and path != "/user" and i < TRIES - 1 and _token_ok(token):
                last = "HTTP 401 (token theek hai, GitHub ne is request ko nahi maana)"  # seen on a slow multi-MB upload (v24.30): retry, do not give up
            elif r.status_code not in RETRY_STATUS or i == TRIES - 1:
                return r
            else:
                last = f"HTTP {r.status_code}"
        SLEEP(3 * (i + 1))
    raise GitError(f"GitHub tak pahunchne mein internet slow/band hai ({last}). {TRIES} baar koshish ki. Net check karo aur Start dobara dabao.")


def _ok(r, what: str):
    if r.status_code >= 300:
        try:
            msg = r.json().get("message", "")
        except ValueError:
            msg = r.text[:150]
        hint = {401: "GitHub token galat/expire hai. Terminal mein `gh auth login` chalao (ya API Keys page par 'GitHub login (CLI)' dabao), phir dobara try karo.", 403: "Token ko repo likhne ki permission nahi (classic token: 'repo' scope; fine-grained: Contents + Administration write).",
                404: "Token ko is repo/file ki permission nahi ('repo' aur '.github/workflows' ke liye 'workflow' scope chahiye)."}.get(r.status_code, "")
        raise GitError(f"GitHub ({what}) ne mana kiya ({r.status_code}). {hint} {msg}".strip(), r.status_code)
    return r.json() if r.content else {}


def repo_exists(token: str, name: str) -> dict:
    """Look only: who is logged in and whether github.com/<you>/<name> already exists."""
    me = _ok(_call(token, "GET", "/user"), "user")["login"]
    r = _call(token, "GET", f"/repos/{me}/{name}")
    return {"me": me, "exists": r.status_code == 200, "url": f"https://github.com/{me}/{name}", "private": bool(r.status_code == 200 and r.json().get("private"))}


def set_private(token: str, name: str, private: bool = True) -> dict:
    """Change github.com/<you>/<name> to private (or public) and read it back, so we only say 'done' when GitHub really shows it."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name or ""):
        raise GitError("Repo ka naam sahi nahi hai.")
    me = _ok(_call(token, "GET", "/user"), "user")["login"]
    base = f"/repos/{me}/{name}"
    cur = _ok(_call(token, "GET", base), "repo dekhna")
    if bool(cur.get("private")) != private:
        _ok(_call(token, "PATCH", base, json={"private": private}), "repo visibility")
        cur = _ok(_call(token, "GET", base), "repo dobara dekhna")
    return {"me": me, "url": f"https://github.com/{me}/{name}", "private": bool(cur.get("private"))}


CHUNK_BYTES = 400_000  # the whole project is ~3.5 MB: one request of that size kept timing out / being cut on a slow link (v24.30)
CHUNK_ENTRIES = 150


def _tree(token: str, base: str, entries: list[dict], base_tree: str = "") -> dict:
    body: dict = {"tree": entries}
    if base_tree:
        body["base_tree"] = base_tree
    return _ok(_call(token, "POST", base + "/git/trees", json=body), "files upload")


def _chunks(entries: list[dict]):
    cur: list[dict] = []
    size = 0
    for en in entries:
        n = len(en.get("content") or "") + 200
        if cur and (size + n > CHUNK_BYTES or len(cur) >= CHUNK_ENTRIES):
            yield cur
            cur, size = [], 0
        cur.append(en)
        size += n
    if cur:
        yield cur


def _tree_all(token: str, base: str, entries: list[dict]) -> dict:
    """Build the ONE complete tree in small requests: the first has no base_tree (so it is still a from-scratch snapshot - removed files
    never survive), each next one adds its files on top of the previous result. Every request is small and can be retried alone."""
    sha = ""
    for part in _chunks(entries):
        sha = _tree(token, base, part, sha)["sha"]
    return {"sha": sha} if sha else _tree(token, base, [])


def remote_version(token: str, name: str) -> str:
    """Version number of the code that is on GitHub right now (reads api/app/version.py of <you>/<name>), '' when unknown or the repo is empty.
    Lets the local app notice OLD code on GitHub by itself (v24.42)."""
    try:
        me = _ok(_call(token, "GET", "/user"), "user")["login"]
        r = _call(token, "GET", f"/repos/{me}/{name}/contents/api/app/version.py")
        if r.status_code != 200:
            return ""
        m = re.search(r'VERSION\s*=\s*"([^"]+)"', base64.b64decode(r.json().get("content", "")).decode("utf-8", "replace"))
        return m.group(1) if m else ""
    except (GitError, ValueError, KeyError):
        return ""


def publish(token: str, name: str, private: bool = False, message: str = "AIO Autonomous Business Framework") -> str:
    """Create (or reuse) github.com/<you>/<name> and make its main branch equal to this project's files. Returns the repo URL. Secrets files are never uploaded."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name or ""):
        raise GitError("Repo ka naam sirf akshar, number, '-', '_' ya '.' ho sakta hai.")
    me = _ok(_call(token, "GET", "/user"), "user")["login"]
    r = _call(token, "POST", "/user/repos", json={"name": name, "private": private, "auto_init": True, "description": "AIO Autonomous Business Framework store"})
    if r.status_code == 422:  # already exists: reuse it
        _ok(_call(token, "GET", f"/repos/{me}/{name}"), "repo")
    else:
        _ok(r, "repo banana")
    base = f"/repos/{me}/{name}"
    head = None
    for _ in range(6):  # a brand-new repo needs a moment before its first commit shows up
        g = _call(token, "GET", base + "/git/ref/heads/main")
        if g.status_code == 200:
            head = g.json()["object"]["sha"]
            break
        SLEEP(2)
    if head is None:
        raise GitError("Naye repo ka main branch nahi mila. Thodi der baad dobara try karo.")
    entries = []
    for p in project_files():
        rel = p.relative_to(ROOT).as_posix()
        raw = p.read_bytes()
        try:
            if not raw:
                raise UnicodeDecodeError("utf-8", b"", 0, 1, "empty")  # empty files go through the blob route
            entries.append({"path": rel, "mode": "100644", "type": "blob", "content": raw.decode("utf-8")})
        except UnicodeDecodeError:
            b = _ok(_call(token, "POST", base + "/git/blobs", json={"content": base64.b64encode(raw).decode(), "encoding": "base64"}), "file")
            entries.append({"path": rel, "mode": "100644", "type": "blob", "sha": b["sha"]})
    SKIPPED.clear()
    try:
        tree = _tree_all(token, base, entries)
    except GitError as e:
        # `gh auth login` tokens often lack the `workflow` scope; GitHub then refuses (404/403/422) the WHOLE tree as soon as it holds
        # .github/workflows/*. The keep-alive workflow is optional (the server pings itself), so upload everything else.
        wf = [en for en in entries if en["path"].startswith(WORKFLOW_DIR)]
        if not wf or e.status not in (403, 404, 422):
            raise
        rest = [en for en in entries if not en["path"].startswith(WORKFLOW_DIR)]
        tree = _tree_all(token, base, rest)
        SKIPPED.extend(en["path"] for en in wf)
    commit = _ok(_call(token, "POST", base + "/git/commits", json={"message": message, "tree": tree["sha"], "parents": [head]}), "commit")
    _ok(_call(token, "PATCH", base + "/git/refs/heads/main", json={"sha": commit["sha"], "force": True}), "branch update")
    return f"https://github.com/{me}/{name}"
