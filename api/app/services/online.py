"""Online-only start (v24.46): when everything is already hosted (backend on Render, shop on Vercel, admin behind the private link), double-clicking the
start file must not run the business on this PC. The local app starts only long enough to push a new version (launch.auto_sync), writes the private
Render link into a small file for the launcher, and the launcher opens that link and shuts the local app down. Nothing keeps running locally."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from . import launch
from . import settings_service as S
from . import shopcfg as C

log = logging.getLogger("cheapedeal.online")
OK_WORDS = ("up to date", "updated", "off", "server unreachable")  # outcomes after which the online copy is usable


def hosted(db) -> bool:
    return bool(S.get(db, "host_repo", "") and S.get(db, "host_render_url", ""))


def run_once(session_factory, path: str) -> dict:
    """Sync everything, then describe the result in `path` (JSON, deleted by the launcher). Never raises."""
    try:
        reason = launch.auto_sync(session_factory, wait_s=10)
    except Exception as e:  # the launcher must always get an answer
        log.exception("online sync crashed", extra={"cat": "launch"})
        reason = f"crashed: {type(e).__name__}"
    out = {"reason": reason, "ok": reason in OK_WORDS}
    db = session_factory()
    try:
        out["login_sync"] = launch.sync_admin_login(db)  # v24.47: the login kept on this PC is also set on the Render server
        out["face_reset"] = launch.sync_face_reset(db)
        out["businesses"] = launch.sync_businesses(db)  # v24.49: POD etc. are switched on at the Render server too
        from . import aigw
        out["aigw"] = aigw.push_to_render(db)  # v24.48: free AI provider keys go to the Render server too
        out["url"] = launch.private_url(db)
        out["site"] = S.get(db, "host_vercel_url", "") if not launch.site_on_render(db) else S.get(db, "host_render_url", "")
        out["admin_user"] = "admin"
        out["admin_password"] = C.read_secret(db, "host_env_admin_enc") or ""
    finally:
        db.close()
    try:
        Path(path).write_text(json.dumps(out), encoding="utf-8")
    except OSError:
        log.warning("online result file not written: %s", path, extra={"cat": "launch"})
    return out
