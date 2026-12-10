"""AI Gateway (v24.48): one OpenAI-compatible address inside this project that sits in front of many FREE AI providers (official free tiers: you add
a free key per provider). It lists every model of every provider with a key, picks a model for "auto", and moves on to the next provider when one is
rate-limited or down, so the free limits of all of them add up. Private: the project itself talks to it in-process (no network, no token); the public
URL /aiapi/v1 answers 404 to anyone without the gateway token.
Not included on purpose: tools that reach "free" models by borrowing other websites' chat pages (terms violation, break without warning)."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time

import httpx

from . import settings_service as S
from . import shopcfg as C

# id, name, OpenAI-compatible base URL, where to get the free key, regex of models preferred for "auto"
PRESETS = [
    ("groq", "Groq", "https://api.groq.com/openai/v1", "https://console.groq.com/keys", r"llama.*(70b|versatile)|llama"),
    ("cerebras", "Cerebras", "https://api.cerebras.ai/v1", "https://cloud.cerebras.ai/", r"llama|qwen|gpt-oss"),
    ("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "https://aistudio.google.com/apikey", r"flash"),
    ("openrouter", "OpenRouter (free models)", "https://openrouter.ai/api/v1", "https://openrouter.ai/keys", r":free$"),
    ("mistral", "Mistral", "https://api.mistral.ai/v1", "https://console.mistral.ai/api-keys", r"small|latest"),
    ("nvidia", "NVIDIA NIM", "https://integrate.api.nvidia.com/v1", "https://build.nvidia.com/", r"llama.*instruct|instruct"),
    ("github", "GitHub Models", "https://models.inference.ai.azure.com", "https://github.com/settings/tokens", r"gpt-4o-mini|gpt-4\.1-mini|llama"),
]
NOT_CHAT = re.compile(r"embed|whisper|tts|dall-?e|moderation|image|audio|rerank|transcrib|speech|clip|stable-diffusion|sdxl|imagen|veo|sora|guard", re.I)
COOLDOWN = {429: 60, 401: 600, 403: 600}
MODELS_TTL = 600
_cool: dict[str, float] = {}
_models: dict[str, tuple[float, list[str]]] = {}
SESSION_FACTORY = None  # set at startup: lets the assistant call the gateway in-process
MAX_CUSTOM = 5


class GwError(Exception):
    def __init__(self, msg: str, status: int = 502):
        super().__init__(msg)
        self.status = status


# ---- providers and keys ----------------------------------------------------------------------------------------------------------
def custom_list(db) -> list[dict]:
    try:
        v = json.loads(S.get(db, "aigw_custom", "") or "[]")
        return [x for x in v if isinstance(x, dict) and x.get("id") and x.get("base")] if isinstance(v, list) else []
    except ValueError:
        return []


def providers(db) -> list[dict]:
    out = [{"id": i, "name": n, "base": b, "signup": s, "prefer": p, "custom": False} for i, n, b, s, p in PRESETS]
    out += [{"id": c["id"], "name": c.get("name") or c["id"], "base": c["base"].rstrip("/"), "signup": "", "prefer": "", "custom": True} for c in custom_list(db)]
    for p in out:
        p["key"] = C.read_secret(db, f"aigw_key_{p['id']}")
        p["has_key"] = bool(p["key"])
    return out


def save_key(db, pid: str, key: str) -> None:
    if not re.fullmatch(r"[a-z0-9_]{1,20}", pid) or pid not in {p["id"] for p in providers(db)}:
        raise GwError("Ye provider nahi mila.", 400)
    C.save_secret(db, f"aigw_key_{pid}", key.strip()[:600])
    _models.pop(pid, None)
    _cool.pop(pid, None)
    db.commit()


def add_custom(db, name: str, base: str, key: str) -> str:
    base = base.strip().rstrip("/")
    if not base.lower().startswith(("https://", "http://")):
        raise GwError("Base URL https:// se shuru hona chahiye.", 400)
    items = custom_list(db)
    if len(items) >= MAX_CUSTOM:
        raise GwError(f"Zyada se zyada {MAX_CUSTOM} apne providers.", 400)
    pid = "c" + secrets.token_hex(3)
    items.append({"id": pid, "name": (name.strip() or "Custom")[:40], "base": base})
    S.set_value(db, "aigw_custom", json.dumps(items))
    C.save_secret(db, f"aigw_key_{pid}", key.strip()[:600])
    db.commit()
    return pid


def remove_custom(db, pid: str) -> None:
    S.set_value(db, "aigw_custom", json.dumps([c for c in custom_list(db) if c["id"] != pid]))
    C.save_secret(db, f"aigw_key_{pid}", "")
    db.commit()


# ---- the gateway token (for callers outside this process) ------------------------------------------------------------------------------
def token(db, rotate: bool = False) -> str:
    t = "" if rotate else C.read_secret(db, "aigw_token_enc")
    if not t:
        t = "aio-" + secrets.token_urlsafe(30)
        C.save_secret(db, "aigw_token_enc", t)
        db.commit()
    return t


def token_ok(db, sent: str) -> bool:
    t = C.read_secret(db, "aigw_token_enc")
    return bool(t and sent and hmac.compare_digest(t.encode(), sent.encode()))


# ---- talking to one provider -------------------------------------------------------------------------------------------------------
def _http() -> httpx.Client:
    return C.HTTP or httpx.Client(timeout=60.0, follow_redirects=True)


def _headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}", "User-Agent": "AIO-Gateway/1"}


def models_of(p: dict, force: bool = False) -> list[str]:
    """Chat models of one provider (cached 10 min). Raises GwError with a plain reason."""
    hit = _models.get(p["id"])
    if hit and not force and time.time() - hit[0] < MODELS_TTL:
        return hit[1]
    try:
        r = _http().get(p["base"] + "/models", headers=_headers(p["key"]), timeout=25)
    except httpx.HTTPError as e:
        raise GwError(f"{p['name']}: pahunch nahi paye ({type(e).__name__})")
    if r.status_code != 200:
        raise GwError(f"{p['name']}: {r.status_code} (key galat/expired ya limit?)", r.status_code)
    try:
        data = r.json()
    except ValueError:
        raise GwError(f"{p['name']}: jawab samajh nahi aaya")
    items = data.get("data") if isinstance(data, dict) else data
    ids = []
    for it in items if isinstance(items, list) else []:
        mid = it.get("id") or it.get("name") if isinstance(it, dict) else it
        if isinstance(mid, str) and mid.strip():
            mid = re.sub(r"^models/", "", mid.strip())
            if not NOT_CHAT.search(mid) and mid not in ids:
                ids.append(mid)
    if not ids:
        raise GwError(f"{p['name']}: koi model nahi mila")
    _models[p["id"]] = (time.time(), ids)
    return ids


def _auto_model(p: dict) -> str:
    ids = models_of(p)
    if p["prefer"]:
        for m in ids:
            if re.search(p["prefer"], m, re.I):
                return m
    return ids[0]


def all_models(db) -> tuple[list[dict], list[str]]:
    """-> ([{id, provider, model}], [problems]) over every provider that has a key."""
    out, errs = [], []
    for p in providers(db):
        if not p["has_key"]:
            continue
        try:
            out += [{"id": f"{p['id']}/{m}", "provider": p["id"], "model": m} for m in models_of(p)]
        except GwError as e:
            errs.append(str(e))
    return out, errs


def _candidates(db, want: str) -> list[tuple[dict, str]]:
    ps = [p for p in providers(db) if p["has_key"]]
    want = (want or "auto").strip()
    if want in ("", "auto"):
        res = []
        for p in ps:
            try:
                res.append((p, _auto_model(p)))
            except GwError:
                continue
        return res
    if "/" in want:
        pid, _, model = want.partition("/")
        hit = [p for p in ps if p["id"] == pid]
        if hit:
            return [(hit[0], model)]
    return [(p, want) for p in ps if want in (_models.get(p["id"], (0, []))[1] or [want])]  # a bare model name: providers that list it (or unknown yet)


def chat(db, payload: dict) -> dict:
    """OpenAI chat-completions in, OpenAI response out. Tries the candidates in turn; rate-limited/failed providers rest for a while."""
    cands = _candidates(db, str(payload.get("model", "auto")))
    if not cands:
        raise GwError("Koi provider ready nahi: AI Gateway page par kam se kam ek free key daalo.", 503)
    errs = []
    for p, model in cands:
        if _cool.get(p["id"], 0) > time.time():
            errs.append(f"{p['name']}: abhi aaram par (limit)")
            continue
        body = {k: v for k, v in payload.items() if k != "stream"}
        body["model"] = model
        try:
            r = _http().post(p["base"] + "/chat/completions", headers=_headers(p["key"]), json=body, timeout=90)
        except httpx.HTTPError as e:
            _cool[p["id"]] = time.time() + 30
            errs.append(f"{p['name']}: {type(e).__name__}")
            continue
        if r.status_code == 200:
            try:
                data = r.json()
            except ValueError:
                errs.append(f"{p['name']}: jawab samajh nahi aaya")
                continue
            if isinstance(data, dict):
                data["model"] = f"{p['id']}/{model}"
                data["x_gateway_provider"] = p["id"]
            return data
        if r.status_code in COOLDOWN or r.status_code >= 500:
            _cool[p["id"]] = time.time() + COOLDOWN.get(r.status_code, 30)
        errs.append(f"{p['name']}: {r.status_code} {r.text[:120]}")
        if r.status_code == 400 and len(cands) == 1:
            raise GwError(errs[-1], 400)
    raise GwError(" | ".join(errs)[:600] or "Sab providers fail", 502)


def to_sse(data: dict) -> bytes:
    """A finished answer sent as an event stream (clients that ask for stream=true still work)."""
    try:
        msg = data["choices"][0]["message"]
        chunk = {"id": data.get("id", "gw"), "object": "chat.completion.chunk", "model": data.get("model", ""),
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": msg.get("content") or "", **({"tool_calls": msg["tool_calls"]} if msg.get("tool_calls") else {})}, "finish_reason": data["choices"][0].get("finish_reason") or "stop"}]}
    except (KeyError, IndexError, TypeError):
        chunk = {"error": "bad answer"}
    return f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()


# ---- in-process use by the project's own AI features (assistant.py: Base URL "aigw://local") ----------------------------------------
LOCAL = "aigw://local"


def local_chat(payload: dict) -> dict:
    if SESSION_FACTORY is None:
        raise GwError("Gateway abhi shuru nahi hua.", 503)
    db = SESSION_FACTORY()
    try:
        return chat(db, payload)
    finally:
        db.close()


def local_models() -> dict:
    if SESSION_FACTORY is None:
        raise GwError("Gateway abhi shuru nahi hua.", 503)
    db = SESSION_FACTORY()
    try:
        ms, errs = all_models(db)
        if not ms:
            raise GwError("; ".join(errs) or "Koi provider ready nahi: AI Gateway page par free key daalo.", 503)
        return {"data": [{"id": "auto"}] + [{"id": m["id"]} for m in ms]}
    finally:
        db.close()


# ---- keys travel to the Render server (it has its own database and runs the agents there) ----------------------------------------------
def fingerprint(db) -> str:
    raw = json.dumps({"k": {p["id"]: p["key"] for p in providers(db) if p["has_key"]}, "c": custom_list(db)}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def export(db) -> dict:
    return {"keys": {p["id"]: p["key"] for p in providers(db) if p["has_key"]}, "custom": custom_list(db)}


def import_(db, data: dict) -> int:
    items = [c for c in (data.get("custom") or []) if isinstance(c, dict) and re.fullmatch(r"c[0-9a-f]{6}", str(c.get("id", ""))) and str(c.get("base", "")).startswith("http")][:MAX_CUSTOM]
    S.set_value(db, "aigw_custom", json.dumps([{"id": c["id"], "name": str(c.get("name", ""))[:40], "base": str(c["base"])[:300]} for c in items]))
    n = 0
    ok = {p["id"] for p in providers(db)}
    for pid, key in (data.get("keys") or {}).items():
        if pid in ok and isinstance(key, str) and key.strip():
            C.save_secret(db, f"aigw_key_{pid}", key.strip()[:600])
            _models.pop(pid, None)
            n += 1
    db.commit()
    return n


def push_to_render(db) -> str:
    """Send the provider keys to the Render server when they changed ('set' / 'same' / 'pending' / 'skip')."""
    import os
    backend, ikey = S.get(db, "host_render_url", ""), C.read_secret(db, "host_internal_key_enc")
    if os.getenv("RENDER") or not backend or not ikey or not any(p["has_key"] for p in providers(db)):
        return "skip"
    fp = fingerprint(db)
    if S.get(db, "aigw_pushed_fp", "") == fp:
        return "same"
    try:
        r = C.client().post(backend.rstrip("/") + "/internal/aigw-config", json=export(db), headers={"X-Internal-Key": ikey}, timeout=25)
    except httpx.HTTPError:
        return "pending"
    if r.status_code == 200 and r.json().get("ok"):
        S.set_value(db, "aigw_pushed_fp", fp)
        db.commit()
        return "set"
    return "pending"
