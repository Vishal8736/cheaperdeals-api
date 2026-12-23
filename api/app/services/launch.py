"""Start button, part 1: make sure the store's backend (Render) and website (Vercel) exist and answer; host whatever is missing; then wake the engine.

Everything goes through the providers' own CLIs (you log in once in the browser): Vercel, Render, GitHub (code) and Neon (free database).
Each step checks the REAL state (CLI listing + a live /ping) and logs what it found. Nothing is assumed."""
from __future__ import annotations

import json
from pathlib import Path
import logging
import os
import secrets
import threading
import time

import httpx

from . import diag, engine, gitpush, hostcli, hosting
from ..version import VERSION
from . import settings_service as S
from . import shopcfg as C

log = logging.getLogger("cheapedeal.launch")
SLEEP = time.sleep  # tests replace this
DEFAULT_RENDER = "cheaperdeals-api"
DEFAULT_VERCEL = "cheaperdeals-shop"
DEFAULT_DB = "cheaperdeals"
_LOCK = threading.Lock()
SECRET_KEYS = ["host_env_cj_enc", "host_env_db_enc", "host_env_admin_enc", "host_internal_key_enc"]


class Step(Exception):
    """A launch step failed; the message is for the owner."""


class Gone(Step):
    """The saved Render service no longer exists (deleted in the dashboard). Start forgets it and builds a new one (v24.34)."""


# ---- state / log -------------------------------------------------------------------------------------
def log_of(db) -> list[list[str]]:
    try:
        return json.loads(S.get(db, "launch_log", "") or "[]")
    except ValueError:
        return []


def state(db) -> str:
    st = S.get(db, "launch_state", "") or "idle"
    if st == "running":
        try:
            if time.time() - float(S.get(db, "launch_ts", "0") or 0) > 20 * 60:  # a restart killed the thread: do not stay "running" forever
                return "error"
        except ValueError:
            return "error"
    return st


def _log(db, msg: str, level: str = "info") -> None:
    (log.error if level == "error" else log.info)("%s", _scrub(db, msg), extra={"cat": "launch"})
    rows = log_of(db)
    rows.append([level, msg[:420]])
    S.set_value(db, "launch_log", json.dumps(rows[-60:]))
    db.commit()


def site_on_render(db) -> bool:
    """v24.45: the shop (storefront) is served by the Render server itself, at the same address as the backend (default). Default (v24.46): OFF - the shop stays on Vercel, only the backend and the private admin are on Render; `host_site_on_render=true` serves the shop from Render too."""
    return S.get(db, "host_site_on_render", "false") == "true"


def private_url(db, backend: str = "") -> str:
    """The secret admin link of the Render server (https://<name>.onrender.com/<slug>). Computed on demand and never written to the log (logs get shared)."""
    from .. import gate
    key = C.read_secret(db, "host_internal_key_enc")
    backend = backend or S.get(db, "host_render_url", "")
    if not key or not backend:
        return ""
    return backend.rstrip("/") + "/" + gate.slug_for(key)


def sync_admin_login(db) -> str:
    """v24.47: the admin login typed on this PC (ADMIN_USERNAME / ADMIN_PASSWORD, e.g. in local.env) is also set on the Render server, over the
    X-Internal-Key channel (stored there as a bcrypt hash). Done once per change; a server still on old code (404) is retried at the next sync.
    Returns 'set' / 'same' / 'pending' / 'skip'."""
    import hashlib
    import os
    user, pw = os.getenv("ADMIN_USERNAME", ""), os.getenv("ADMIN_PASSWORD", "")
    backend, key = S.get(db, "host_render_url", ""), C.read_secret(db, "host_internal_key_enc")
    if os.getenv("RENDER") or not (user and pw and backend and key) or len(pw) < 10:
        return "skip"
    fp = hashlib.sha256(f"{user}\0{pw}".encode()).hexdigest()[:16]
    if S.get(db, "host_admin_login_fp", "") == fp:
        return "same"
    try:
        r = C.client().post(backend.rstrip("/") + "/internal/admin-login", json={"username": user, "password": pw}, headers={"X-Internal-Key": key}, timeout=20)
    except httpx.HTTPError:
        return "pending"
    if r.status_code == 200 and r.json().get("ok"):
        S.set_value(db, "host_admin_login_fp", fp)
        C.save_secret(db, "host_env_admin_enc", pw)
        db.commit()
        _log(db, "Render server ka admin login badal diya (jo tumne is PC par rakha hai wahi).", "ok")
        return "set"
    return "pending"  # old server code (404) or a refusal: tried again at the next sync


def sync_businesses(db) -> str:
    """v24.49: the Render server has its own database, and only `affiliate` is ON there at first, so POD (and the other agents) never started. The
    businesses chosen on this PC (setting host_biz_on, default affiliate + pod) are switched on there, and the others off. Once per change;
    a server on old code (404) is retried at the next sync. Returns 'set' / 'same' / 'pending' / 'skip'."""
    import hashlib
    import os
    from . import mode as MODE
    backend, key = S.get(db, "host_render_url", ""), C.read_secret(db, "host_internal_key_enc")
    if os.getenv("RENDER") or not (backend and key):
        return "skip"
    on = sorted({x.strip() for x in S.get(db, "host_biz_on", "affiliate,pod").split(",") if x.strip() in MODE.KEYS})
    fp = hashlib.sha256(",".join(on).encode()).hexdigest()[:16]
    if S.get(db, "host_biz_fp", "") == fp:
        return "same"
    try:
        r = C.client().post(backend.rstrip("/") + "/internal/businesses", json={"on": on}, headers={"X-Internal-Key": key}, timeout=20)
    except httpx.HTTPError:
        return "pending"
    if r.status_code == 200 and r.json().get("ok"):
        S.set_value(db, "host_biz_fp", fp)
        db.commit()
        _log(db, "Render server par ye business chalu kiye: " + (", ".join(on) or "koi nahi") + ".", "ok")
        return "set"
    return "pending"


def sync_face_reset(db) -> str:
    """`run_local.bat --disable-face` cleared this PC's face lock and set a flag: do the same on the Render server (v24.47)."""
    if S.get(db, "face_reset_pending", "") != "true":
        return "skip"
    backend, key = S.get(db, "host_render_url", ""), C.read_secret(db, "host_internal_key_enc")
    if not backend or not key:
        return "skip"
    try:
        r = C.client().post(backend.rstrip("/") + "/internal/face-reset", headers={"X-Internal-Key": key}, timeout=20)
    except httpx.HTTPError:
        return "pending"
    if r.status_code == 200:
        S.set_value(db, "face_reset_pending", "")
        db.commit()
        _log(db, "Render server ka face lock bhi hata diya.", "ok")
        return "done"
    return "pending"


def _scrub(db, text: str) -> str:
    """Hide every secret before it reaches the page (same rules as the log files)."""
    diag.refresh_secrets(db)
    return diag.redact(text)


REAL_WARN = ("nahi ho paya", "fail", "rukawat", "mana kiya", "nahi pahunch", "nahi de raha", "login nahi", "abhi tak koi product", "nahi mila", "galat", "expire", "access nahi")


def problems(db) -> list[dict]:
    """Everything that is wrong right now, for the banner at the top of the Start page (v24.33): warnings/errors of the last Start, connections whose
    test failed (e.g. Printful without a Store) and checks that block Start. Each has a plain-words fix when one is known."""
    from ..models import Connection
    out: list[dict] = []
    seen: set[str] = set()

    def add(level: str, title: str, msg: str) -> None:
        msg = _scrub(db, msg)[:400]
        if msg in seen:
            return
        seen.add(msg)
        h = diag.hint_for(msg)
        out.append({"level": level, "title": title, "msg": msg, "fix": h["fix"] if h else "", "hint_title": h["title"] if h else ""})

    for lv, m in log_of(db):
        if lv == "error" or (lv == "warn" and any(w in m.lower() for w in REAL_WARN)):  # progress notes ("update karta hun", "build karne bol raha hun") are not problems
            add("error" if lv == "error" else "warn", "Start", m)
    try:
        pre = json.loads(S.get(db, "host_preflight", "") or "{}")
        for i in pre.get("checks", []):
            if i.get("ok") is False:
                add("warn", i.get("name", "Jaanch"), f"{i.get('name', '')}: {i.get('detail', '')}" + (f" Fix: {i['fix']}" if i.get("fix") else ""))
    except (ValueError, TypeError):
        pass
    for c in db.query(Connection).filter(Connection.enabled.is_(True), Connection.last_status == "error").order_by(Connection.id).all():
        add("error", c.name, f"{c.name}: {c.last_error or 'test fail hua'}")
    out.sort(key=lambda x: 0 if x["level"] == "error" else 1)
    return out[:12]


def wanted(db) -> bool:
    """Use the launcher once a provider login was started/confirmed, and when this copy is not itself the Render server."""
    return not os.getenv("RENDER") and S.get_bool(db, "host_use_cli")


LOGIN_SLEEP = time.sleep  # tests replace this
LOGIN_POLL = 3.0


def _need_login(db, which: str, sf=None) -> dict:
    """Make sure `which` CLI is installed and logged in. Not logged in: start its browser login ourselves and wait for the person to
    allow it (so Start needs no separate login step). A CLI that is not installed cannot be fixed from here: say how to install it."""
    st = hostcli.status(which)
    if not st["installed"]:
        raise Step(f"{hostcli.LABEL[which]} CLI is computer par nahi mili. " + st["hint"])
    if st["logged_in"]:
        return st
    if sf is None:
        raise Step(f"{hostcli.LABEL[which]} mein login nahi hai. API Keys page par '{hostcli.SHORT[which]} login (CLI)' dabao, browser mein allow karo, phir Start dobara dabao.")
    _log(db, f"{hostcli.LABEL[which]} mein login nahi hai. Browser khol raha hun: wahan allow karo, main yahin intezaar kar raha hun (10 minute tak).", "warn")
    hostcli.start_login(sf, which, background=True)
    shown = False
    deadline = time.monotonic() + hostcli.LOGIN_MAX + 60
    info: dict = {}
    while time.monotonic() < deadline:
        with sf() as s2:
            info = hostcli.login_info(s2, which)
        if not shown and (info.get("url") or info.get("lines")):
            extra = " | ".join(l for l in (info.get("lines") or []) if "code" in l.lower())[:200]
            _log(db, "Browser na khule to ye link kholo: " + (info.get("url") or "(link abhi aaya nahi)") + (f"  [{extra}]" if extra else ""))
            shown = True
        if info.get("state") in ("done", "failed"):
            break
        LOGIN_SLEEP(LOGIN_POLL)
    st = hostcli.status(which)
    if st["logged_in"]:
        _log(db, f"{hostcli.LABEL[which]} login ho gaya ({st['who']}).", "ok")
        return st
    tail = " / ".join((info.get("lines") or [])[-2:])
    raise Step(f"{hostcli.LABEL[which]} login poora nahi hua ({tail or 'browser mein allow nahi kiya'}). API Keys page se dobara try karo ya terminal mein khud login karo.")


def make_repo_private(db) -> tuple[bool, str]:
    """Make the project's GitHub repo private with the person's own `gh` login. Returns (ok, message). Also remembers the choice so a repo Start has to
    create later is private too."""
    name = (S.get(db, "host_repo", "") or "").rstrip("/").split("/")[-1] or (S.get(db, "host_render_name", "") or DEFAULT_RENDER)
    try:
        st = hostcli.status("github")
        if not st["installed"]:
            return False, "GitHub CLI (gh) computer par nahi hai. " + st["hint"]
        if not st["logged_in"]:
            return False, "GitHub mein login nahi hai. API Keys page par 'GitHub login (CLI)' dabao, phir dobara try karo."
        r = gitpush.set_private(hostcli.github_token(), name, True)
    except (hostcli.CliError, gitpush.GitError) as e:
        return False, _scrub(db, str(e))[:300]
    if not r["private"]:
        return False, f"GitHub ne {r['url']} ko private nahi dikhaya. GitHub par repo Settings > Danger Zone > Change visibility se khud karo."
    S.set_value(db, "host_repo_private", "true")
    S.set_value(db, "host_repo", r["url"])
    db.commit()
    return True, (f"{r['url']} ab private hai: sirf tumhara GitHub account dekh sakta hai. "
                  "Dhyan: Render ko is private repo ka access chahiye (Render dashboard > Account Settings > GitHub > Configure, aur is repo ko allow karo), warna naya code build nahi hoga.")


GH_RETRY_S = 6 * 3600.0  # a permission/login screen the person ignored is not thrown at them again before this


def _auto_gh_on(db) -> bool:
    return S.get(db, "auto_gh_login", "true") == "true"


def _recently(db, key: str) -> bool:
    try:
        return time.time() - float(S.get(db, key, "0") or 0) < GH_RETRY_S
    except ValueError:
        return False


def _gh_add_workflow_scope(db, sf) -> None:
    """v24.42: the GitHub login (`gh auth login`) often lacks the `workflow` scope, so .github/workflows/* was skipped on every upload and the
    person was told to type `gh auth refresh ...`. The project now runs that itself (one browser click to allow), at most once per 6 hours."""
    if sf is None or not _auto_gh_on(db):
        return
    sc = hostcli.github_scopes()
    if not sc or "workflow" in sc or _recently(db, "gh_refresh_ts"):
        return
    S.set_value(db, "gh_refresh_ts", str(time.time()))
    db.commit()
    _log(db, "GitHub token mein 'workflow' permission nahi. Browser mein ek baar Allow karo, main khud `gh auth refresh` chala raha hun (10 minute tak intezaar).", "warn")
    hostcli.start_login(sf, "github", background=False, args=hostcli.REFRESH_ARGS)
    info = {}
    with sf() as s2:
        info = hostcli.login_info(s2, "github")
    _log(db, "Permission mil gayi." if info.get("state") == "done" else "Permission nahi mili (zaruri nahi, baaki sab upload hoga).", "ok" if info.get("state") == "done" else "warn")


def _warn_skipped(db) -> None:
    if gitpush.SKIPPED:
        _log(db, "GitHub token ko 'workflow' permission nahi, isliye keep-alive file (" + ", ".join(gitpush.SKIPPED) + ") upload nahi hui. Zaruri nahi: server khud ko ping karta hai. Agli baar Start/auto-update ye permission browser mein khud maangega (terminal mein kuch chalana nahi padega).", "warn")


def _wait(cond, tries: int, every: int, note=None) -> bool:
    """Poll cond up to `tries` times, `every` seconds apart - and never longer than tries*every seconds on the CLOCK. (A slow cond used to stretch this: v24.36's
    version probe could take over a minute per try, so '3 minute' waits ran for tens of minutes.) note(minutes_left) is called about once a minute."""
    start = time.monotonic()
    budget = tries * every
    last_note = start
    for i in range(tries):
        if cond():
            return True
        now = time.monotonic()
        if now - start >= budget:
            break
        if note and now - last_note >= 60:
            last_note = now
            note(max(0, int((budget - (now - start)) / 60 + 0.5)))
        if i < tries - 1:
            SLEEP(every)
    return False


# ---- steps -----------------------------------------------------------------------------------------------
def _match_service(db, svcs: list[dict]) -> dict | None:
    """The Render service that is ours: saved id, else the usual name, else one built from our GitHub repo."""
    sid, name = S.get(db, "host_render_service", ""), (S.get(db, "host_render_name", "") or DEFAULT_RENDER)
    repo = S.get(db, "host_repo", "").rstrip("/").lower().removesuffix(".git")
    return (next((x for x in svcs if sid and x["id"] == sid), None) or next((x for x in svcs if x["name"] == name), None)
            or next((x for x in svcs if repo and x.get("repo", "").rstrip("/").lower().removesuffix(".git").endswith(repo.split("github.com/")[-1])), None))


def detect(db, svcs: list[dict] | None = None) -> list[dict]:
    """Look at what already exists, change nothing. One entry per piece: state found / missing / unknown (+ a sentence).
    Start uses it to decide what to build; the Website jodo page shows it."""
    out: list[dict] = []

    def add(key, label, state, detail):
        out.append({"key": key, "label": label, "state": state, "detail": detail})
    if svcs is None:
        try:
            svcs = hostcli.render_services()
        except hostcli.CliError as e:
            add("render", "Render (backend)", "unknown", _scrub(db, str(e))[:200])
    if svcs is not None:
        m = _match_service(db, svcs)
        if m:
            add("render", "Render (backend)", "found", f"{m['name']} ({m['url'] or 'address nahi'})")
        else:
            add("render", "Render (backend)", "missing", f"'{S.get(db, 'host_render_name', '') or DEFAULT_RENDER}' nahi mili ({len(svcs)} services dekhi): nayi banegi")
    repo = S.get(db, "host_repo", "")
    if repo:
        add("github", "GitHub (code)", "found", f"{repo} (save hai)")
    else:
        try:
            st = hostcli.status("github")
            if st["logged_in"]:
                r = gitpush.repo_exists(hostcli.github_token(), (S.get(db, "host_render_name", "") or DEFAULT_RENDER))
                add("github", "GitHub (code)", "found" if r["exists"] else "missing", r["url"] + (" pehle se hai" if r["exists"] else " nahi hai: code upload hoga"))
            else:
                add("github", "GitHub (code)", "unknown", "login nahi / CLI nahi: zarurat padi to Start khud login karwayega")
        except (hostcli.CliError, gitpush.GitError) as e:
            add("github", "GitHub (code)", "unknown", _scrub(db, str(e))[:200])
    if C.read_secret(db, "host_env_db_enc"):
        add("neon", "Neon (database)", "found", "address save hai")
    else:
        try:
            st = hostcli.status("neon")
            if st["logged_in"]:
                p = hostcli.neon_find(DEFAULT_DB)
                add("neon", "Neon (database)", "found" if p else "missing", f"'{DEFAULT_DB}' " + ("project pehle se hai" if p else "nahi hai: free database banega"))
            else:
                add("neon", "Neon (database)", "unknown", "login nahi / CLI nahi: zarurat padi to Start khud login karwayega")
        except hostcli.CliError as e:
            add("neon", "Neon (database)", "unknown", _scrub(db, str(e))[:200])
    if site_on_render(db):
        add("vercel", "Dukaan (Render par hi)", "found", "dukaan Render server se hi chalti hai: alag Vercel ki zarurat nahi")
        return out
    site = S.get(db, "host_vercel_url", "") or f"https://{S.get(db, 'host_vercel_project', '') or DEFAULT_VERCEL}.vercel.app"
    if hosting.alive(site, "/api/ping"):
        add("vercel", "Vercel (dukaan)", "found", f"{site} khuli hai aur /api se backend tak pahunchti hai")
    else:
        add("vercel", "Vercel (dukaan)", "missing", f"{site} par dukaan nahi mili: deploy hogi")
    return out


def _store_detect(db, items: list[dict]) -> None:
    S.set_value(db, "host_detect", json.dumps({"ts": time.time(), "items": items}))
    db.commit()


def _ensure_backend(db, sf=None, svcs: list[dict] | None = None) -> str:
    name = S.get(db, "host_render_name", "") or DEFAULT_RENDER
    if svcs is None:
        _log(db, "Render check: tumhari services dekh raha hun...")
        svcs = hostcli.render_services()
    svc = _match_service(db, svcs)
    if svc:
        if not svc["url"]:
            raise Step(f"Render service '{svc['name']}' ka address nahi mila.")
        S.set_value(db, "host_render_service", svc["id"])
        S.set_value(db, "host_render_url", svc["url"])
        S.set_value(db, "host_backend_url", svc["url"])
        db.commit()
        _log(db, f"Backend pehle se maujood hai: {svc['name']} ({svc['url']}). Wahi use kar raha hun.", "ok")
        url = svc["url"]
    else:
        url = _create_backend(db, name, sf)
    _log(db, "Backend jaga raha hun (free Render ko uthne mein ek minute lag sakta hai)...")
    if not _wait(lambda: hosting.alive(url), 60, 10, note=lambda m: _log(db, f"Render ki pehli build abhi chal rahi hai... (lagbhag {m} minute aur intezaar)")):
        raise Step(f"Backend ({url}) /ping ka jawab nahi de raha. Render dashboard > us service > Logs dekho (build fail ya database address galat ho sakta hai), phir Start dobara dabao.")
    _log(db, "Backend jawab de raha hai.", "ok")
    _check_version(db, url)
    return url


def remote_version(url: str, tries: int = 3, timeout: int = 20) -> str:
    """The version the Render server reports. A server that is still waking up or finishing its build can miss one answer, so ask a few times before
    deciding it is 'old' (v24.36: a single missed answer made Start push the same code again and wait 8 minutes for a second build)."""
    for i in range(max(1, tries)):
        try:
            r = C.client().get(url.rstrip("/") + "/health", timeout=timeout)
            v = str(r.json().get("version", ""))  # v24.76: any status - a 503 (database down) still carries the version
            if v:
                return v
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
        if i < tries - 1:
            SLEEP(5)
    return ""


def _check_version(db, url: str) -> None:
    rv = remote_version(url)
    S.set_value(db, "host_remote_version", rv)
    if rv == VERSION:
        return
    _log(db, f"Render par code v{rv or 'purana (version nahi batata)'} chal raha hai, is computer par v{VERSION} hai. "
             "Naya code bhejne ke liye 'Render par naya code bhejo' dabao (Website jodo page).", "warn")


RENDER_ACCESS_TRIES = 12
RENDER_ACCESS_EVERY = 15


def _render_access_help(repo: str) -> str:
    return (f"Render ki GitHub app ko {repo} ka access nahi hai (naya ya private repo ho to aisa hota hai). Fix (1 minute): https://github.com/settings/installations kholo > "
            "'Render' > Configure > 'Repository access' mein 'All repositories' chuno (ya ye repo select karo) > Save.")


def _render_create_waiting(db, name: str, repo: str, env: dict) -> dict:
    """render services create; when Render says the repo is 'unfetchable' (its GitHub app has no access to a new/private repo) say exactly how to fix it and
    keep retrying for ~3 minutes, so the person only grants access once and Start carries on by itself (v24.34)."""
    last = ""
    for i in range(RENDER_ACCESS_TRIES):
        try:
            return hostcli.render_create(db, name, repo, "main", env)
        except hostcli.CliError as e:
            msg = str(e)
            if not ("unfetchable" in msg.lower() or "repository url is invalid" in msg.lower()):
                raise
            last = msg
            if i == 0:
                _log(db, "Render repo tak nahi pahunch pa raha. " + _render_access_help(repo), "warn")
                _log(db, "Access dene ke baad kuch dabana nahi: main 3 minute tak khud dobara try karta rahunga.", "info")
        SLEEP(RENDER_ACCESS_EVERY)
    _log(db, "Ya phir GitHub repo ko public kar do (repo Settings > Change visibility; code mein secret files nahi jaati). Phir Start dobara dabao.", "warn")
    raise Step("Render ab bhi repo nahi padh pa raha. " + _render_access_help(repo))


def _verify_saved(db, sf=None) -> None:
    """Before building: 'found (save hai)' only meant a saved address. Look whether the GitHub repo and the Neon project still exist, so a deleted one is
    rebuilt instead of Start trusting a dead address (v24.34). Never stops Start: when it cannot look, it says nothing is verified."""
    repo = S.get(db, "host_repo", "")
    try:
        if repo and hostcli.status("github")["logged_in"]:
            name = repo.rstrip("/").split("/")[-1]
            if not gitpush.repo_exists(hostcli.github_token(), name)["exists"]:
                _log(db, f"GitHub par {repo} ab nahi hai (delete hua). Naya bana kar code daalunga, Render ko uska access dena hoga.", "warn")
    except (hostcli.CliError, gitpush.GitError, httpx.HTTPError):
        pass
    try:
        if C.read_secret(db, "host_env_db_enc") and hostcli.status("neon")["logged_in"] and hostcli.neon_find(DEFAULT_DB) is None:
            C.save_secret(db, "host_env_db_enc", "")
            db.commit()
            _log(db, "Neon par purana database nahi mila (delete hua). Naya free database banaunga.", "warn")
    except (hostcli.CliError, httpx.HTTPError):
        pass


BACKUP_KEEP = 5


def remote_activity(db, hours: int = 24) -> str:
    """The Render server's own activity text (its database is separate from this computer's). '' when not hosted / asleep / old version (v24.39)."""
    backend = S.get(db, "host_render_url", "")
    key = C.read_secret(db, "host_internal_key_enc")
    if not backend or not key:
        return ""
    try:
        r = C.client().get(backend.rstrip("/") + "/internal/activity", params={"hours": hours}, headers={"X-Internal-Key": key}, timeout=8)
        return r.json().get("text", "") if r.status_code == 200 else ""
    except (httpx.HTTPError, ValueError):
        return ""


def backup_folder() -> Path:
    return gitpush.ROOT / "backups"


def _backup_before_update(db, backend: str) -> str:
    """Before the Render server's code is replaced: download a full JSON copy of its (Neon) database to THIS computer (backups/neon-*.json.gz, newest 5 kept).
    Never stops an update: an old server without the endpoint, or no internal key yet, just says so (v24.35). Returns a short status for tests."""
    key = C.read_secret(db, "host_internal_key_enc")
    if not key or not backend:
        return "no key"
    try:
        r = C.client_long().get(backend.rstrip("/") + "/internal/backup-json", headers={"X-Internal-Key": key}, timeout=120)
    except httpx.HTTPError:
        _log(db, "Update se pehle database ka backup nahi le paya (server jawab nahi de raha). Update phir bhi jaari hai.", "warn")
        return "unreachable"
    if r.status_code != 200:
        _log(db, "Update se pehle database ka backup nahi ho paya (" + ("server purana hai, ye naya feature use nahi" if r.status_code in (404, 405) else f"jawab {r.status_code}") + "). Update jaari hai.", "info")
        return f"http {r.status_code}"
    folder = backup_folder()
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"neon-{time.strftime('%Y%m%d-%H%M%S')}-v{S.get(db, 'host_remote_version', '') or 'x'}.json.gz"
    f.write_bytes(r.content)
    for old in sorted(folder.glob("neon-*.json.gz"))[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)
    _log(db, f"Update se pehle database ka backup is computer par rakh liya: backups/{f.name} ({len(r.content) // 1024} KB). Wapas lane ke liye: python scripts/restore_json_backup.py <file> <DATABASE_URL>", "ok")
    return "saved"


def reset_saved(db) -> int:
    """The 'Purani yaad hatao' button: forget the saved Render/Vercel/Neon addresses so the next Start looks again and builds whatever is really missing.
    Deletes NOTHING on Render, Vercel, Neon or GitHub, and keeps the repo name, keys and passwords."""
    n = 0
    for k in ("host_render_service", "host_render_url", "host_backend_url", "host_vercel_url", "host_vercel_backend", "host_site_hash",
              "host_remote_version", "host_pushed_hash", "host_detect", "host_dups"):
        if S.get(db, k, ""):
            S.set_value(db, k, "")
            n += 1
    if C.read_secret(db, "host_env_db_enc"):
        C.save_secret(db, "host_env_db_enc", "")  # the CLI hands the same address back; a deleted project gets a new one
        n += 1
    db.commit()
    return n


def _extra_services(db, svcs: list[dict]) -> list[dict]:
    """Render services built from our repo (or named like ours) that are NOT the one in use: leftovers of earlier tries. Look only, nothing is removed."""
    mine = _match_service(db, svcs)
    repo = S.get(db, "host_repo", "").rstrip("/").lower().removesuffix(".git").split("github.com/")[-1]
    name = S.get(db, "host_render_name", "") or DEFAULT_RENDER
    out = [x for x in svcs if (not mine or x["id"] != mine["id"]) and ((repo and x.get("repo", "").rstrip("/").lower().removesuffix(".git").endswith(repo)) or x["name"].startswith(name))]
    S.set_value(db, "host_dups", json.dumps([{"id": x["id"], "name": x["name"], "url": x.get("url", "")} for x in out]))
    db.commit()
    return out


def final_report(db, backend: str, site: str) -> None:
    """One last line that says in one glance whether every piece is on this version (v24.35)."""
    parts, ok = [], True
    here, was = gitpush.fingerprint(), S.get(db, "host_pushed_hash", "")
    gh = (not was) or was == here
    parts.append("GitHub: " + ("naya" if gh else "purana (Start/Update dabao)"))
    ok &= gh
    rv = remote_version(backend)
    parts.append(f"Render: v{rv}" + ("" if rv == VERSION else f" (yahan v{VERSION}: build chal raha hoga)"))
    ok &= rv == VERSION
    try:
        d = C.client().get(backend.rstrip("/") + "/health?schema=1", timeout=60).json()
    except (httpx.HTTPError, ValueError):
        d = {}
    neon = {True: "theek", False: "columns kam"}.get(d.get("schema_ok"), "check nahi hua")
    parts.append("Neon: " + neon)
    ok &= d.get("schema_ok") is not False
    alive = hosting.alive(site, "/api/ping")
    parts.append(("Dukaan (Render): " if site_on_render(db) else "Vercel: ") + ("chal rahi, backend tak pahunchti hai" if alive else "backend tak nahi pahunch rahi"))
    ok &= alive
    _log(db, "Report: " + " | ".join(parts), "ok" if ok else "warn")


def _create_backend(db, name: str, sf=None) -> str:
    _log(db, f"Render par '{name}' nahi mili. Nayi bana raha hun.", "warn")
    from . import mode as MODE
    cj = C.read_secret(db, "host_env_cj_enc")
    if not cj and MODE.is_on(db, "dropship"):  # only the dropship business needs CJ; affiliate and POD-only do not (v24.38)
        raise Step("CJ API key pehle API Keys page par daalo (Render par bane server ko wahi chahiye).")
    _verify_saved(db, sf)
    # database: Neon (free), created through its CLI; the address is saved sealed so this happens once
    if not C.read_secret(db, "host_env_db_enc"):
        _need_login(db, "neon", sf)
        _log(db, "Neon par free database bana raha hun...")
    dbu = hostcli.neon_database(db, DEFAULT_DB)
    db.commit()
    adm = C.read_secret(db, "host_env_admin_enc")
    if not adm:
        adm = secrets.token_urlsafe(14)  # Render server's admin login; shown on the Website jodo page ("Password dikhao")
        C.save_secret(db, "host_env_admin_enc", adm)
        db.commit()
    repo = S.get(db, "host_repo", "")
    _need_login(db, "github", sf)
    _log(db, "Naya code GitHub par pehle daal raha hun (secret files nahi jaati; repo delete ho chuka ho to naya ban jata hai)...")
    try:
        repo = gitpush.publish(hostcli.github_token(), repo.rstrip("/").split("/")[-1] if repo else name, private=S.get_bool(db, "host_repo_private"))
        _warn_skipped(db)
    except gitpush.GitError as e:
        raise Step(str(e))
    S.set_value(db, "host_repo", repo)
    S.set_value(db, "host_pushed_hash", gitpush.fingerprint())  # Render is about to build exactly this: no second push right after (v24.36)
    db.commit()
    _log(db, f"Code yahan hai: {repo}", "ok")
    try:
        if gitpush.repo_exists(hostcli.github_token(), repo.rstrip("/").split("/")[-1]).get("private"):
            _log(db, "Dhyan: repo private hai, isliye Render ko iska access chahiye. Agar Render mana kare to: https://github.com/settings/installations > Render > Configure > ye repo allow karo (Start khud dobara try karega).", "info")
    except (gitpush.GitError, hostcli.CliError, httpx.HTTPError):
        pass
    predicted = f"https://{name}.onrender.com"
    env = {"BUSINESS_MODE": MODE.current(db), "BIZ_ON": ",".join(k for k in MODE.KEYS if MODE.is_on(db, k)), "DATABASE_URL": dbu, "ADMIN_PASSWORD": adm, "PUBLIC_URL": predicted, "KEEPALIVE_URL": predicted,
           "DRY_RUN": "false" if S.get_bool(db, "host_live") else "true"}
    if cj:
        env["CJ_API_KEY"] = cj
    r = _render_create_waiting(db, name, repo, env)
    db.commit()
    _log(db, f"Render service ban gayi: {r['url']}. Pehli build 3-5 minute leti hai.", "ok")
    if r["url"].rstrip("/") != predicted:
        _log(db, "Render ne alag address diya; keep-alive Render ke apne address se chalega (RENDER_EXTERNAL_URL).", "warn")
    return r["url"]


def _ensure_site(db, backend: str) -> str:
    if site_on_render(db):  # v24.45: no Vercel step; the Render server serves the shop at "/" and the admin panel behind the private link
        if not _wait(lambda: hosting.alive(backend, "/api/ping"), 12, 5):
            raise Step(f"Dukaan {backend} khuli par /api/ping jawab nahi de raha. Render ka build abhi chal raha hoga: thodi der baad Start dobara dabao.")
        S.set_value(db, "shop_site_url", backend)
        db.commit()
        _log(db, f"Dukaan Render par live hai: {backend}  |  Private admin link: Website jodo page par 'Private link' dabao (log mein nahi likhta, kyunki logs share hote hain).", "ok")
        return backend
    proj = S.get(db, "host_vercel_project", "") or DEFAULT_VERCEL
    site = S.get(db, "host_vercel_url", "")
    _log(db, "Vercel check: tumhara project dekh raha hun...")
    fp = hosting.site_fingerprint(backend)
    if site and S.get(db, "host_vercel_backend", "") == backend and hosting.alive(site, "/api/ping"):
        S.set_value(db, "shop_site_url", site)
        db.commit()
        if S.get(db, "auto_update", "true") != "true" or S.get(db, "host_site_hash", "") == fp:
            _log(db, f"Website pehle se maujood hai, naya hai aur backend se jui hai: {site}. Wahi use kar raha hun.", "ok")
            return site
        _log(db, "Website ka design/code is computer par naya hai. Vercel par update kar raha hun (1-3 minute)...", "warn")
    _log(db, f"Vercel par '{proj}' deploy kar raha hun (1-3 minute)...", "warn")
    site = hostcli.vercel_deploy(db, proj, backend)["site"]  # returns only after the deployment finished
    S.set_value(db, "host_site_hash", fp)
    db.commit()
    if not _wait(lambda: hosting.alive(site, "/api/ping"), 12, 5):
        raise Step(f"Dukaan {site} khuli par /api se backend tak nahi pahunch rahi. Vercel project mein 'Deployment Protection' band karo aur dobara Start dabao.")
    _log(db, f"Website live hai: {site}", "ok")
    return site


def _wake_remote(db, backend: str, site: str) -> None:
    key = C.read_secret(db, "host_internal_key_enc")
    if not key:
        _log(db, "Ye Render server maine nahi banaya, isliye usse Start nahi bhej sakta. Uske admin login mein jaakar wahan Start dabao.", "warn")
        return
    live = S.get_bool(db, "host_live")
    for _ in range(4):
        try:
            r = C.client().post(backend.rstrip("/") + "/internal/engine/start", headers={"X-Internal-Key": key}, json={"live": live, "site_url": site}, timeout=30)
            if r.status_code == 200:
                _log(db, "Render wale server ka engine Start ho gaya" + (" (LIVE: asli orders CJ ko jayenge)." if live else " (Rehearsal mode: asli orders abhi CJ ko nahi jayenge)."), "ok")
                _watch_products(db, backend, key)
                return
            if r.status_code == 401:
                _log(db, "Render server ki internal key alag hai (shayad kisi aur ne banaya). Uske admin login se Start dabao.", "warn")
                return
        except httpx.HTTPError:
            pass
        SLEEP(5)
    raise Step("Render server ko Start ka signal nahi pahunch paya. Thodi der baad Start dobara dabao.")


def _sync_cj_key(db, backend: str, key: str) -> None:
    """An existing Render server only got the CJ key when it was created. If it has none (or an older one) while this computer has it,
    send it over the same private channel Start already uses, so the Catalog agent can really import products (v24.33)."""
    cj = C.read_secret(db, "host_env_cj_enc")
    if not cj:
        return
    try:
        st = C.client().get(backend.rstrip("/") + "/internal/engine/status", headers={"X-Internal-Key": key}, timeout=20)
        if st.status_code != 200 or st.json().get("cj_key") is not False:
            return
        r = C.client().post(backend.rstrip("/") + "/internal/cj-key", headers={"X-Internal-Key": key}, json={"key": cj}, timeout=60)
        if r.status_code == 200:
            _log(db, "Render server ke paas CJ key nahi thi: ab bhej di aur wahan test kiya (" + str(r.json().get("message", ""))[:120] + ").", "ok" if r.json().get("ok") else "warn")
        else:
            _log(db, f"Render server ko CJ key bhejne par jawab {r.status_code} aaya (purana version? 'Render par naya code bhejo' dabao).", "warn")
    except (httpx.HTTPError, ValueError):
        _log(db, "Render server ko CJ key bhejne ki koshish fail hui; Start dobara dabao.", "warn")


def _sync_connections(db, backend: str, key: str) -> None:
    """The Render server has its OWN database, so a Printful/Printify (POD) connection made on this computer does not exist there and the POD agents would
    have nothing to print with. Send each missing one over the private Start channel (it is re-sealed there with the server's own key) (v24.36)."""
    from ..models import Connection
    from ..secretbox import unseal
    rows = db.query(Connection).filter(Connection.enabled.is_(True), Connection.type.in_(("pod_printful", "pod_printify"))).all()
    if not rows:
        return
    try:
        st = C.client().get(backend.rstrip("/") + "/internal/engine/status", headers={"X-Internal-Key": key}, timeout=20)
        have = set(st.json().get("connection_types") or []) if st.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return
    if have is None:
        return
    for c in rows:
        if c.type in have:
            continue
        try:
            sec = unseal(C.SECRET_KEY, c.secrets_enc) if c.secrets_enc else {}
            r = C.client().post(backend.rstrip("/") + "/internal/connection", headers={"X-Internal-Key": key}, timeout=60,
                                json={"type": c.type, "name": c.name, "config": json.loads(c.config_json or "{}"), "secrets": sec})
            ok = r.status_code == 200 and r.json().get("ok")
            _log(db, f"{c.name}: Render server par bhej diya, wahan test: " + (str(r.json().get("message", ""))[:120] if r.status_code == 200 else f"jawab {r.status_code} (purana server?)"),
                 "ok" if ok else "warn")
        except (httpx.HTTPError, ValueError):
            _log(db, f"{c.name} ko Render server par bhejne ki koshish fail hui; Start dobara dabao.", "warn")


def _watch_products(db, backend: str, key: str) -> None:
    """Start made the Render agents run at once (the Catalog agent imports from CJ and lists on the website). Look, for a few minutes, whether products
    really arrive and say so; never fails Start (the agent keeps trying every 30 minutes)."""
    from . import mode as MODE
    if not MODE.is_on(db, "dropship") and MODE.is_on(db, "pod"):
        _sync_connections(db, backend, key)
        _log(db, "POD mode: CJ ki zaroorat nahi, Printful/Printify se kaam hota hai. Printful connection Render ko bhej diya (agar pehle se nahi tha). "
                 "Render server ka apna database hai, isliye uske admin se POD products banao ya import karo.", "info")
        return
    if MODE.is_affiliate(db):
        _log(db, "Affiliate mode: Render par Affiliate agent har ghante products aur earnings laata hai. Render server ka apna database hai, isliye wahan bhi "
                 "(uske admin ke Programs page par) apne program jodo aur 'Abhi import karo' dabao.", "info")
        return
    _log(db, "Catalog agent CJ se products la raha hai, dekh raha hun aaye ya nahi (3 minute tak)...")
    last = None
    _sync_cj_key(db, backend, key)
    _sync_connections(db, backend, key)
    for i in range(18):
        try:
            r = C.client().get(backend.rstrip("/") + "/internal/engine/status", headers={"X-Internal-Key": key}, timeout=20)
        except httpx.HTTPError:
            r = None
        if r is not None and r.status_code == 200:
            try:
                last = r.json()
            except ValueError:
                last = None
            if last and int(last.get("listed", 0)) > 0:
                _log(db, f"Render par {last['listed']} products website par lag gaye ({last.get('products', 0)} import hue). Dukaan mein dikhne chahiye.", "ok")
                return
        elif r is not None and r.status_code in (401, 404):
            _log(db, "Render server par products ki ginti nahi padh paya (purana version?). 'Render par naya code bhejo' dabao, phir Start.", "warn")
            return
        SLEEP(10)
    why = ""
    if last and last.get("catalog_error"):
        why = f" Rukawat: {last['catalog_error']}"
    elif last and last.get("cj_key") is False:
        why = " Rukawat: Render server ke paas CJ key nahi hai (API Keys page par CJ key daal kar Start dobara dabao)."
    elif last and last.get("catalog_last"):
        why = f" Agent ka aakhri haal: {last['catalog_last']}"
    elif last:
        why = " Render par agent ne abhi tak kuch likha nahi (shayad server abhi jaag raha hai)."
    _log(db, "Abhi tak koi product website par nahi laga." + why + " Agent har 30 minute mein khud try karta hai. Render admin > Agents/Diagnostics mein wajah dikhegi; CJ key aur CJ stock check karo.", "warn")


AUTO_DEPLOY_TRIES = 9


def _push_code(db, sf, backend: str) -> None:
    """Send this computer's code to GitHub and wait until Render runs it. Raises Step/CliError/GitError when it cannot."""
    if not S.get(db, "host_repo", ""):
        raise Step("GitHub repo abhi bana nahi hai (pehli baar Start mein banta hai).")
    repo = S.get(db, "host_repo", "")
    _need_login(db, "github", sf)
    _backup_before_update(db, backend)
    _gh_add_workflow_scope(db, sf)
    _log(db, f"Naya code (v{VERSION}) GitHub par bhej raha hun...")
    gitpush.publish(hostcli.github_token(), repo.rstrip("/").split("/")[-1])
    _warn_skipped(db)
    _log(db, "Code GitHub par pahunch gaya.", "ok")
    probe = lambda: remote_version(backend, tries=1, timeout=10) == VERSION  # noqa: E731  one quick look per round, the loop does the repeating
    if probe():  # same version number, code differs: Render rebuilds in the background, the old one serves until it is ready
        S.set_value(db, "host_pushed_hash", gitpush.fingerprint())
        db.commit()
        _log(db, "Render naya build bana raha hai (2-4 minute). Tab tak purana server chalta rahega, phir apne aap badal jayega.", "ok")
        return
    sid = S.get(db, "host_render_service", "")
    logs = f" Build ki galti yahan dikhegi: https://dashboard.render.com/web/{sid}/logs" if sid else " Render dashboard > service > Logs mein build ki galti dekho."
    _log(db, "Render ke auto-deploy ka intezaar (1.5 minute tak)...")  # on this setup Render's own auto-deploy never showed up (3 of 3 logs): do not sit 3 minutes
    if not _wait(probe, AUTO_DEPLOY_TRIES, 10):
        _log(db, "Auto-deploy nahi dikha. Render ko seedha build karne bol raha hun...", "warn")
        _need_login(db, "render", sf)
        if not sid:
            raise Step("Render service ka ID save nahi hai. Render dashboard mein 'Manual Deploy > Deploy latest commit' dabao.")
        try:
            hostcli.render_deploy(sid)
        except hostcli.CliError as e:
            if "not found" in str(e).lower() and "service" in str(e).lower():
                for k in ("host_render_service", "host_render_url", "host_backend_url"):
                    S.set_value(db, k, "")
                db.commit()
                raise Gone("Render service ab nahi hai (delete hui). Purani yaad hata di, nayi bana raha hun.")
            raise
        _log(db, "Render ne build shuru kar diya. Free plan par 3-6 minute lagte hain; main har minute batata rahunga (10 minute tak ruk sakta hun).")
        if not _wait(probe, 60, 10, note=lambda m: _log(db, f"Render ka build abhi chal raha hai... (lagbhag {m} minute aur intezaar)")):
            raise Step("Render par naya code 10 minute mein nahi chala." + logs)
    S.set_value(db, "host_remote_version", VERSION)
    S.set_value(db, "host_pushed_hash", gitpush.fingerprint())
    db.commit()
    _log(db, f"Render par ab v{VERSION} chal raha hai.", "ok")


def auto_update(db, sf, backend: str) -> None:
    """Part of Start: if the Render server runs older code than this computer has, send the new code first. Never stops Start: when the update cannot be done
    (no GitHub login, GitHub refusing) Start says so and carries on with the old server."""
    if S.get(db, "auto_update", "true") != "true":
        return
    here, was = gitpush.fingerprint(), S.get(db, "host_pushed_hash", "")
    rv = remote_version(backend)
    S.set_value(db, "host_remote_version", rv)
    if rv == VERSION and (not was or was == here):
        S.set_value(db, "host_pushed_hash", here)
        db.commit()
        _log(db, f"Render par code already naya hai (v{VERSION}).", "ok")
        return
    if rv == VERSION:
        _log(db, f"Render par v{VERSION} hi chal raha hai, par is computer ka code badla hua hai. Naya code bhejta hun...", "warn")
    else:
        _log(db, f"Render par code purana hai (server v{rv or '?'}, yahan v{VERSION}). Pehle update karta hun...", "warn")
    try:
        _push_code(db, sf, backend)
    except Gone:
        raise
    except (Step, hostcli.CliError, gitpush.GitError, httpx.HTTPError) as e:  # a network error must never crash Start (v24.29)
        _log(db, "Render ka code update nahi ho paya, purane code ke saath Start kar raha hun: " + _scrub(db, str(e))[:240], "warn")


def _neon_check(db, backend: str) -> None:
    """After the code is on Render: its /health says whether the Neon database matches this version (the server adds new columns by itself at start-up; it never
    drops or deletes anything). So 'new first, old removed' holds for code (GitHub tree replaced, Render swaps after the build) and the database only grows."""
    try:
        r = C.client().get(backend.rstrip("/") + "/health?schema=1", timeout=60)
        d = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return
    if d.get("schema_ok") is True:
        _log(db, f"Neon database v{d.get('version', '?')} ke hisaab se theek hai (purana data jyon ka tyon, naye column apne aap jud gaye).", "ok")
    elif d.get("schema_ok") is False:
        _log(db, "Neon database mein ye naye column abhi nahi hain: " + ", ".join(d.get("schema_missing", [])[:5]) + ". Render server ko restart karo (Render dashboard > Manual Deploy).", "warn")
    else:
        _log(db, "Render ka server purana hai, isliye Neon database ka version abhi check nahi ho paya.", "info")


def update_remote(session_factory, actor: str = "admin") -> bool:
    """The 'Render par naya code bhejo' button: send this computer's code to GitHub; Render builds it; wait until Render reports this version."""
    if not _LOCK.acquire(blocking=False):
        return False
    db = session_factory()
    try:
        S.set_value(db, "launch_state", "running")
        S.set_value(db, "launch_ts", str(time.time()))
        S.set_value(db, "launch_log", "[]")
        db.commit()
        repo, backend = S.get(db, "host_repo", ""), S.get(db, "host_render_url", "")
        if not repo or not backend:
            raise Step("Pehle Start dabao: Render server aur GitHub repo abhi bane hi nahi hain.")
        _push_code(db, session_factory, backend)
        S.set_value(db, "launch_state", "ok")
        db.commit()
        return True
    except (Step, hostcli.CliError, gitpush.GitError) as e:
        db.rollback()
        S.set_value(db, "launch_state", "error")
        _log(db, _scrub(db, str(e)), "error")
    except Exception as e:
        db.rollback()
        S.set_value(db, "launch_state", "error")
        log.exception("update crashed", extra={"cat": "launch"})
        _log(db, _scrub(db, f"Andar ki galti: {type(e).__name__}: {e}")[:250] + " (Diagnostics page par poora trace hai)", "error")
    finally:
        db.close()
        _LOCK.release()
    return False


def auto_sync(session_factory, wait_s: int = 15) -> str:
    """v24.29: runs BY ITSELF a little after the app starts (local copy only). A new version of this project (a new zip, a code fix) is then
    sent to everything that is already hosted: GitHub -> Render (rebuild) and Vercel (website), without pressing Start.
    Safe by design: only after a first successful Start (repo + Render address are saved), only with `auto_update` on (Settings; default on),
    only when something really differs (server version or this computer's file hash), and it never opens a browser login - when a CLI is not
    logged in it only says so. Returns a short reason (used by tests and the log)."""
    if os.getenv("RENDER"):
        return "this is the Render server"
    db = session_factory()
    try:
        if not S.get_bool(db, "host_use_cli") or S.get(db, "auto_update", "true") != "true":
            return "off"
        repo, backend = S.get(db, "host_repo", ""), S.get(db, "host_render_url", "")
        if not repo or not backend:
            return "not hosted yet"
        rv = ""
        for _ in range(4):  # free Render sleeps: the first answer can take a minute
            rv = remote_version(backend)
            if rv:
                break
            SLEEP(wait_s)
        if not rv:
            # v24.76: a server that stays dead (database down, crash loop) must still get the new code - otherwise the fix can never reach it.
            # Push at most every 6 hours so a slow build is not restarted again and again.
            if _recently(db, "unreach_push_ts") and S.get(db, "host_pushed_hash", "") == gitpush.fingerprint():  # new code since the last push -> never wait
                log.info("auto-sync: Render server jawab nahi de raha, code kuch der pehle hi bheja tha - intezaar", extra={"cat": "launch"})
                return "server unreachable"
            S.set_value(db, "unreach_push_ts", str(time.time()))
            db.commit()
            log.info("auto-sync: Render server jawab nahi de raha - naya code phir bhi bhej raha hun (shayad wahi kharab hai)", extra={"cat": "launch"})
        here, was = gitpush.fingerprint(), S.get(db, "host_pushed_hash", "")
        code_due = rv != VERSION or bool(was and was != here)  # rv "" (server dead) counts as different
        gh_note = ""
        if not code_due and hostcli.status("github")["logged_in"]:  # v24.42: the Render copy is current, but is the one on GitHub? (old commit)
            try:
                gv = gitpush.remote_version(hostcli.github_token(), repo.rstrip("/").split("/")[-1])
            except (hostcli.CliError, OSError):
                gv = ""
            if gv and gv != VERSION:
                code_due, gh_note = True, f"GitHub par purana code v{gv} hai"
        on_render = site_on_render(db)
        site, site_was = ("" if on_render else S.get(db, "host_vercel_url", "")), S.get(db, "host_site_hash", "")
        site_due = bool(site and site_was and S.get(db, "host_vercel_backend", "") == backend and site_was != hosting.site_fingerprint(backend))
        if site and not site_due and not hosting.alive(site, "/api/ping"):
            site_due = True  # the website was deleted / stopped on Vercel while the server is fine: put it back (v24.35)
        if not code_due and not site_due:
            return "up to date"
        need = (["github", "render"] if code_due else []) + (["vercel"] if site_due else [])
        out = [w for w in need if not hostcli.status(w)["logged_in"]]
        if out:
            # v24.42: the project logs in by itself (browser opens, one Allow click) instead of asking the person to type gh/vercel/render commands.
            # Not more often than every 6 hours, and never when the person switched `auto_gh_login` off.
            if not _auto_gh_on(db) or _recently(db, "auto_login_ts"):
                log.warning("auto-sync: naya version hai par %s mein login nahi. API Keys page se login karo ya Start dabao.", ", ".join(out), extra={"cat": "launch"})
                return "login needed: " + ",".join(out)
            S.set_value(db, "auto_login_ts", str(time.time()))
            db.commit()
            log.info("auto-sync: %s mein login nahi, browser khol kar khud login karwa raha hun", ", ".join(out), extra={"cat": "launch"})
    finally:
        db.close()
    if not _LOCK.acquire(blocking=False):
        return "busy"
    db = session_factory()
    try:
        S.set_value(db, "launch_state", "running")
        S.set_value(db, "launch_ts", str(time.time()))
        S.set_value(db, "launch_log", "[]")
        db.commit()
        _log(db, (gh_note + ". " if gh_note else "") + (f"Naya version mila (yahan v{VERSION}, Render par v{rv}): apne aap sab jagah update kar raha hun..." if rv != VERSION else f"Code badla hai (version v{VERSION} hi hai): apne aap sab jagah update kar raha hun..."), "warn")
        if code_due:
            _push_code(db, session_factory, backend)
        if site_due or code_due:
            if not site_on_render(db) and (site_due or not S.get(db, "host_vercel_url", "")):
                _need_login(db, "vercel", session_factory)
            _ensure_site(db, backend)
        S.set_value(db, "launch_state", "ok")
        _log(db, "Auto-update poora: GitHub, Render aur Vercel naye version par hain.", "ok")
        return "updated"
    except (Step, hostcli.CliError, gitpush.GitError, httpx.HTTPError) as e:
        db.rollback()
        S.set_value(db, "launch_state", "error")
        _log(db, "Auto-update ruk gaya: " + _scrub(db, str(e))[:240] + " (Start dabane par dobara try hoga)", "error")
        return "failed"
    except Exception as e:
        db.rollback()
        S.set_value(db, "launch_state", "error")
        log.exception("auto-sync crashed", extra={"cat": "launch"})
        _log(db, _scrub(db, f"Andar ki galti: {type(e).__name__}: {e}")[:250], "error")
        return "crashed"
    finally:
        db.close()
        _LOCK.release()


AUTO_SYNC_EVERY = 1800.0  # seconds between checks while the app keeps running


def auto_sync_later(session_factory, delay: float = 30.0, every: float = AUTO_SYNC_EVERY) -> threading.Event:
    """Check ~30 s after start, then every 30 min: a new version is noticed whenever it appears (new zip copied over + app restarted, or the
    code changed while running), and a failed attempt (slow net, logged-out CLI) is simply tried again later. Returns the stop flag."""
    stop = threading.Event()

    def go():
        if stop.wait(delay):  # let the app, scheduler and supplier self-test settle first
            return
        while True:
            try:
                log.info("auto-sync: %s", auto_sync(session_factory), extra={"cat": "launch"})
            except Exception:
                log.exception("auto-sync failed", extra={"cat": "launch"})
            if stop.wait(every):
                return
    threading.Thread(target=go, daemon=True, name="auto-sync").start()
    return stop


def preflight(db) -> list[dict]:
    """A check of everything Start needs, WITHOUT changing anything: what is ready, what is missing, what to do about it."""
    items: list[dict] = []

    def add(name, ok, detail, fix=""):
        items.append({"name": name, "ok": ok, "detail": detail, "fix": fix})
    from . import mode as MODE
    cj = bool(C.read_secret(db, "host_env_cj_enc"))
    if not MODE.is_on(db, "dropship") and not MODE.is_affiliate(db):
        add("CJ API key", None, "POD mode mein zaroori nahi" + (" (save hai)" if cj else ""))
    elif MODE.is_affiliate(db):
        add("CJ API key", None, "affiliate mode mein zaroori nahi" + (" (save hai)" if cj else ""))
        from ..models import Connection
        progs = db.query(Connection).filter(Connection.kind == "affiliate", Connection.enabled.is_(True)).count()
        add("Affiliate program", progs > 0, f"{progs} jura hai" if progs else "koi nahi jura", "" if progs else "Programs page par koi program jodo (Awin, CJ Affiliate, impact, Amazon ...).")
    else:
        add("CJ API key", cj, "save hai" if cj else "daali nahi gayi", "" if cj else "API Keys page par CJ key daalo.")
    sts = {}
    for w in hostcli.PROVIDERS:
        st = hostcli.status(w)
        sts[w] = st
        S.set_value(db, f"cli_status_{w}", json.dumps(st))
    have_backend = bool(S.get(db, "host_render_service", ""))
    needs = {"vercel": "" if site_on_render(db) else "dukaan deploy karne ke liye", "render": "backend dhundne/banane ke liye",
             "github": "" if S.get(db, "host_repo", "") else "code upload ke liye (pehli baar)",
             "neon": "" if (C.read_secret(db, "host_env_db_enc") or have_backend) else "free database ke liye (pehli baar)"}
    for w in hostcli.PROVIDERS:
        st = sts[w]
        why = needs[w]
        if st["logged_in"]:
            add(hostcli.LABEL[w], True, f"login hai ({st['who']})")
        elif not why:
            add(hostcli.LABEL[w], None, "abhi zarurat nahi (pehle se bana hua hai)")
        elif not st["installed"]:
            add(hostcli.LABEL[w], False, f"CLI nahi mili, {why} chahiye", st["hint"] or hostcli.INSTALL[w])
        else:
            add(hostcli.LABEL[w], False, f"login nahi hai, {why} chahiye", f"API Keys page par '{hostcli.SHORT[w]} login (CLI)' dabao.")
    svcs = None
    if sts["render"]["logged_in"]:
        try:
            svcs = hostcli.render_services()
        except hostcli.CliError as e:
            add("Render access", False, _scrub(db, str(e))[:250], "Upar ka error padho; workspace ka masla ho to terminal mein `render workspace set`.")
    if svcs is not None or not sts["render"]["logged_in"]:
        found = detect(db, svcs) if svcs is not None else [i for i in detect(db, []) if i["key"] != "render"]
        _store_detect(db, found)
        for i in found:
            add("Detection: " + i["label"], True if i["state"] == "found" else None, ("mila: " if i["state"] == "found" else ("nahi mila: " if i["state"] == "missing" else "pata nahi: ")) + i["detail"])
        m = _match_service(db, svcs) if svcs else None
        if m and m["url"] and hosting.alive(m["url"]):
            rv = remote_version(m["url"])
            add("Render ka code version", rv == VERSION, f"Render par v{rv or 'purana'}, yahan v{VERSION}", "" if rv == VERSION else "Website jodo page par 'Render par naya code bhejo' dabao.")
    S.set_value(db, "host_preflight", json.dumps({"ts": time.time(), "checks": items}))
    db.commit()
    return items


# ---- entry points ----------------------------------------------------------------------------------------------
def run(session_factory, actor: str = "admin") -> bool:
    """Whole launch. Safe to call from a thread. Returns True when everything is up and the local engine started."""
    if not _LOCK.acquire(blocking=False):
        return False
    db = session_factory()
    try:
        S.set_value(db, "launch_state", "running")
        S.set_value(db, "launch_ts", str(time.time()))
        S.set_value(db, "launch_log", "[]")
        db.commit()
        if not site_on_render(db):
            _need_login(db, "vercel", session_factory)
        _need_login(db, "render", session_factory)
        _log(db, "Render CLI login theek hai." if site_on_render(db) else "Vercel aur Render CLI login theek hai.")
        _log(db, "Detection: dekh raha hun kya-kya pehle se bana hai...")
        svcs = hostcli.render_services()
        found = detect(db, svcs)
        _store_detect(db, found)
        _extra_services(db, svcs)
        word = {"found": "mila", "missing": "nahi mila", "unknown": "pata nahi"}
        _log(db, "Detection: " + " | ".join(f"{i['label']}: {word[i['state']]}" for i in found))
        todo = [i["label"] for i in found if i["state"] == "missing"]
        _log(db, ("Jo nahi mila wo ab khud banaunga: " + ", ".join(todo) + ".") if todo else "Sab kuch pehle se hai, bas jod kar Start kar raha hun.", "ok" if not todo else "info")
        backend = _ensure_backend(db, session_factory, svcs)
        try:
            auto_update(db, session_factory, backend)
        except Gone as g:  # the service was deleted while Start ran: forget it, build a new one, and put the new code on it
            _log(db, str(g), "warn")
            backend = _ensure_backend(db, session_factory, hostcli.render_services())
            auto_update(db, session_factory, backend)
        _neon_check(db, backend)
        site = _ensure_site(db, backend)
        _wake_remote(db, backend, site)
        engine.start(db, actor)
        S.set_value(db, "launch_state", "ok")
        final_report(db, backend, site)
        _log(db, f"Sab ready. Dukaan: {site} | Backend/admin: {backend}", "ok")
        return True
    except (Step, hostcli.CliError, gitpush.GitError) as e:
        db.rollback()
        S.set_value(db, "launch_state", "error")
        _log(db, _scrub(db, str(e)), "error")
    except Exception as e:  # never leave the page stuck on "running"
        db.rollback()
        S.set_value(db, "launch_state", "error")
        log.exception("launch crashed", extra={"cat": "launch"})
        _log(db, _scrub(db, f"Andar ki galti: {type(e).__name__}: {e}")[:250] + " (Diagnostics page par poora trace hai)", "error")
    finally:
        db.close()
        _LOCK.release()
    return False


def begin(session_factory, actor: str, background: bool) -> None:
    if background:
        threading.Thread(target=run, args=(session_factory, actor), daemon=True, name="launch").start()
    else:
        run(session_factory, actor)
