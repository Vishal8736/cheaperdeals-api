"""v24.63: one-time phone pairing link. NO username/password is ever put in a link.
The owner (already signed in, 2FA done) makes a link on /mobileapp; it works ONCE and for 10 minutes. Opening it on the phone signs that phone in
(long-lived session cookie, renewed every time the app is used) and opens the private gate, so no username/password has to be typed on the phone."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time

from sqlalchemy.orm import Session

from . import settings_service as S

KEY = "pair_pending"
TTL = 600


def _h(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


def create(db: Session) -> str:
    """A new link replaces any older unused one (only one can be open at a time)."""
    tok = secrets.token_urlsafe(32)
    S.set_value(db, KEY, json.dumps({"h": _h(tok), "exp": int(time.time()) + TTL}))
    db.commit()
    return tok


def consume(db: Session, tok: str) -> bool:
    """True once for a valid unexpired token, and the token is gone afterwards."""
    try:
        d = json.loads(S.get(db, KEY, "") or "{}")
    except ValueError:
        d = {}
    ok = bool(d.get("h")) and bool(tok) and hmac.compare_digest(d["h"], _h(tok)) and int(d.get("exp", 0)) >= time.time()
    if ok or d.get("exp", 0) < time.time():
        S.set_value(db, KEY, "")  # used or expired: gone
        db.commit()
    return ok


def peek(db: Session, tok: str) -> bool:
    """Valid and unexpired, without using it up (link-preview bots only GET; the real use is the button's POST)."""
    try:
        d = json.loads(S.get(db, KEY, "") or "{}")
    except ValueError:
        return False
    return bool(d.get("h")) and bool(tok) and hmac.compare_digest(d["h"], _h(tok)) and int(d.get("exp", 0)) >= time.time()
