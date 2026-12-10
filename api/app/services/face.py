"""Face lock (v24.47): second step of the login, done by the device's own Windows Hello / Face ID / Android face unlock (WebAuthn).
Credentials are stored per website address (a passkey made on localhost does not work on the Render address, by design): register it on each."""
from __future__ import annotations

import json
import time

from . import settings_service as S

KEY = "face_creds"
PENDING_S = 300  # after the password, the face step must follow within 5 minutes


def load(db) -> list[dict]:
    try:
        v = json.loads(S.get(db, KEY, "") or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def save(db, creds: list[dict]) -> None:
    S.set_value(db, KEY, json.dumps(creds))
    db.commit()


def for_rp(db, rp: str) -> list[dict]:
    return [c for c in load(db) if c.get("rp") == rp]


def add(db, rp: str, cred: dict, name: str) -> None:
    creds = [c for c in load(db) if c.get("id") != cred["id"]]
    creds.append({**cred, "rp": rp, "name": (name or "Device")[:40], "added": int(time.time())})
    save(db, creds)


def remove(db, cred_id: str) -> None:
    save(db, [c for c in load(db) if c.get("id") != cred_id])


def update_count(db, cred_id: str, count: int) -> None:
    creds = load(db)
    for c in creds:
        if c.get("id") == cred_id:
            c["count"] = count
    save(db, creds)
