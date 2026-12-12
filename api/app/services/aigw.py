"""AI Gateway (v24.48, widened in v24.50): one OpenAI-compatible address inside this project that sits in front of 23 AI providers (the free-tier ones first, pay-per-use ones
only when you allow them; you add a key per provider and can edit each Base URL). It lists every model of every provider with a key, picks a model for "auto", and moves on to the next provider when one is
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

# id, name, OpenAI-compatible base URL, where to get the key, regex of models preferred for "auto", tier.
# tier "free" = has an official free tier (used by "auto" by default); "paid" = pay-per-use (used by "auto" only when you switch "paid bhi" on, or when you name its model yourself).
# v24.50: the catalog grew from 7 to 23 providers. The URLs come from the providers' own OpenAI-compatibility docs as I know them: NOT checked live from here; a wrong or
# changed one shows up at "Test + models" and can be fixed on the page (Base URL box) without touching code.
PRESETS = [
    ("groq", "Groq", "https://api.groq.com/openai/v1", "https://console.groq.com/keys", r"llama.*(70b|versatile)|llama", "free"),
    ("cerebras", "Cerebras", "https://api.cerebras.ai/v1", "https://cloud.cerebras.ai/", r"llama|qwen|gpt-oss", "free"),
    ("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "https://aistudio.google.com/apikey", r"flash", "free"),
    ("openrouter", "OpenRouter (free models)", "https://openrouter.ai/api/v1", "https://openrouter.ai/keys", r":free$", "free"),
    ("mistral", "Mistral", "https://api.mistral.ai/v1", "https://console.mistral.ai/api-keys", r"small|latest", "free"),
    ("nvidia", "NVIDIA NIM", "https://integrate.api.nvidia.com/v1", "https://build.nvidia.com/", r"llama.*instruct|instruct", "free"),
    ("github", "GitHub Models", "https://models.inference.ai.azure.com", "https://github.com/settings/tokens", r"gpt-4o-mini|gpt-4\.1-mini|llama", "free"),
    ("sambanova", "SambaNova", "https://api.sambanova.ai/v1", "https://cloud.sambanova.ai/apis", r"llama|deepseek|qwen", "free"),
    ("huggingface", "Hugging Face (router)", "https://router.huggingface.co/v1", "https://huggingface.co/settings/tokens", r"llama|qwen|deepseek", "free"),
    ("cohere", "Cohere", "https://api.cohere.ai/compatibility/v1", "https://dashboard.cohere.com/api-keys", r"command-r|command-a", "free"),
    ("together", "Together AI", "https://api.together.xyz/v1", "https://api.together.ai/settings/api-keys", r"llama.*turbo|llama|qwen", "paid"),
    ("fireworks", "Fireworks AI", "https://api.fireworks.ai/inference/v1", "https://fireworks.ai/account/api-keys", r"llama|qwen|deepseek", "paid"),
    ("deepinfra", "DeepInfra", "https://api.deepinfra.com/v1/openai", "https://deepinfra.com/dash/api_keys", r"llama|qwen|deepseek", "paid"),
    ("hyperbolic", "Hyperbolic", "https://api.hyperbolic.xyz/v1", "https://app.hyperbolic.xyz/settings", r"llama|qwen|deepseek", "paid"),
    ("novita", "Novita AI", "https://api.novita.ai/v3/openai", "https://novita.ai/settings/key-management", r"llama|qwen|deepseek", "paid"),
    ("siliconflow", "SiliconFlow", "https://api.siliconflow.com/v1", "https://cloud.siliconflow.com/account/ak", r"qwen|deepseek|llama", "paid"),
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "https://platform.deepseek.com/api_keys", r"chat|reasoner", "paid"),
    ("moonshot", "Moonshot (Kimi)", "https://api.moonshot.ai/v1", "https://platform.moonshot.ai/console/api-keys", r"kimi|moonshot", "paid"),
    ("qwen", "Alibaba Qwen (DashScope)", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "https://bailian.console.alibabacloud.com/", r"qwen-(plus|max|turbo)|qwen", "paid"),
    ("zai", "Z.ai (GLM)", "https://api.z.ai/api/paas/v4", "https://z.ai/manage-apikey/apikey-list", r"glm", "paid"),
    ("xai", "xAI (Grok)", "https://api.x.ai/v1", "https://console.x.ai/", r"grok", "paid"),
    ("openai", "OpenAI", "https://api.openai.com/v1", "https://platform.openai.com/api-keys", r"gpt-4o-mini|gpt-4\.1-mini|gpt", "paid"),
    ("anthropic", "Anthropic (Claude)", "https://api.anthropic.com/v1", "https://console.anthropic.com/settings/keys", r"sonnet|haiku", "paid"),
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


def base_overrides(db) -> dict:
    try:
        v = json.loads(S.get(db, "aigw_bases", "") or "{}")
        return {k: x for k, x in v.items() if isinstance(x, str) and x.startswith(("http://", "https://"))} if isinstance(v, dict) else {}
    except ValueError:
        return {}


def allow_paid(db) -> bool:
    return S.get(db, "aigw_allow_paid", "") == "true"


def providers(db) -> list[dict]:
    ov = base_overrides(db)
    out = [{"id": i, "name": n, "base": ov.get(i, b).rstrip("/"), "default_base": b, "signup": sg, "prefer": pf, "tier": t, "custom": False} for i, n, b, sg, pf, t in PRESETS]
    out += [{"id": c["id"], "name": c.get("name") or c["id"], "base": c["base"].rstrip("/"), "default_base": c["base"].rstrip("/"), "signup": "", "prefer": "", "tier": "custom", "custom": True}
            for c in custom_list(db)]
    for p in out:
        p["key"] = C.read_secret(db, f"aigw_key_{p['id']}")
        p["has_key"] = bool(p["key"])
    return out


def set_base(db, pid: str, base: str) -> None:
    """Change the Base URL of a catalog provider (empty = back to the built-in one) or of one of your own."""
    base = base.strip().rstrip("/")
    if base and not base.lower().startswith(("https://", "http://")):
        raise GwError("Base URL https:// se shuru hona chahiye.", 400)
    if pid in {x[0] for x in PRESETS}:
        ov = base_overrides(db)
        if base:
            ov[pid] = base[:300]
        else:
            ov.pop(pid, None)
        S.set_value(db, "aigw_bases", json.dumps(ov))
    elif pid in {c["id"] for c in custom_list(db)}:
        if not base:
            raise GwError("Apne provider ka Base URL khali nahi ho sakta (hatana ho to 'Hatao' dabao).", 400)
        S.set_value(db, "aigw_custom", json.dumps([{**c, "base": base[:300]} if c["id"] == pid else c for c in custom_list(db)]))
    else:
        raise GwError("Ye provider nahi mila.", 400)
    _models.pop(pid, None)
    _cool.pop(pid, None)
    db.commit()


def set_allow_paid(db, on: bool) -> None:
    S.set_value(db, "aigw_allow_paid", "true" if on else "false")
    db.commit()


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


def _headers(key: str, pid: str = "") -> dict:
    h = {"Authorization": f"Bearer {key}", "User-Agent": "AIO-Gateway/1"}
    if pid == "anthropic":  # Anthropic's own header names, sent next to the Bearer one
        h.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    return h


def models_of(p: dict, force: bool = False) -> list[str]:
    """Chat models of one provider (cached 10 min). Raises GwError with a plain reason."""
    hit = _models.get(p["id"])
    if hit and not force and time.time() - hit[0] < MODELS_TTL:
        return hit[1]
    try:
        r = _http().get(p["base"] + "/models", headers=_headers(p["key"], p["id"]), timeout=25)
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


KINDS = ("code", "reason", "fast", "long", "vision", "general")
_SIZE = re.compile(r"(?<![\d.a-z])(\d{1,3}(?:\.\d)?)b(?![a-z])")
_OLD = re.compile(r"llama-?2|gpt-3\.5|text-davinci|babbage|claude-(1|2|instant)|gemma-?2b|\bopt-|falcon|vicuna|alpaca", re.I)
_KIND_BONUS = {
    "code": re.compile(r"coder|code|devstral|codestral", re.I),
    "reason": re.compile(r"r1|reason|think|\bo[134]\b|o[134]-|qwq|gpt-oss|deepseek|kimi|glm|grok-[34]|opus", re.I),
    "fast": re.compile(r"flash|mini|small|instant|\b8b|haiku|lite|turbo|nano|scout", re.I),
    "long": re.compile(r"gemini|1m|long|128k|200k|claude|llama-4|scout|maverick|gpt-4\.1|kimi", re.I),
    "vision": re.compile(r"vision|\bvl\b|-vl|gpt-4o|gpt-4\.1|gemini|llama-4|claude|pixtral|qwen.*vl", re.I),
    "general": re.compile(r"versatile|70b|large|pro\b|sonnet|gpt-4|llama-3\.[13]|llama-4|deepseek-chat|qwen3|command-a|grok|glm|kimi", re.I),
}


def model_score(model: str, kind: str = "general") -> float:
    """How well a model id fits the kind of job (a heuristic from the name: size, family, 'flash/mini' = fast, 'coder' = code ...)."""
    m = model.lower()
    sizes = [float(x) for x in _SIZE.findall(m)]
    size = max(sizes) if sizes else 0.0
    sc = 0.0
    if kind == "fast":
        sc -= min(size, 80) / 4 if size >= 7 else 12 if size else 0
    else:
        sc += min(size, 400) / 10
    sc += 30 if _KIND_BONUS.get(kind, _KIND_BONUS["general"]).search(m) else 0
    sc += 6 if kind != "general" and _KIND_BONUS["general"].search(m) else 0
    sc -= 40 if _OLD.search(m) else 0
    if kind != "vision" and re.search(r"vision|\bvl\b|-vl", m):
        sc -= 15
    return sc


def classify(payload: dict) -> str:
    """What kind of job is this request? Reads the last user message: pictures, code words, maths/reasoning words, very long text, very short question."""
    msgs = [m for m in (payload.get("messages") or []) if isinstance(m, dict)]
    total, last, images = 0, "", False
    for m in msgs:
        c = m.get("content")
        if isinstance(c, list):
            txt = " ".join(str(x.get("text", "")) for x in c if isinstance(x, dict))
            images = images or any(isinstance(x, dict) and x.get("type") == "image_url" for x in c)
        else:
            txt = str(c or "")
        total += len(txt)
        if m.get("role") == "user":
            last = txt
    low = last.lower()
    if images:
        return "vision"
    if total > 24000:
        return "long"
    if "```" in last or re.search(r"\b(def |class |function|traceback|stack trace|bug|compile|regex|sql|python|javascript|typescript|html|css|code|script|api|error:)\b", low):
        return "code"
    if re.search(r"\b(prove|derive|step by step|solve|calculate|equation|theorem|logic|puzzle|why does|reason|math|probability)\b", low):
        return "reason"
    if len(last) < 240 and total < 1500:
        return "fast"
    return "general"


def _auto_model(p: dict, kind: str = "general") -> str:
    ids = models_of(p)
    pref = p["prefer"]
    return max(ids, key=lambda m: model_score(m, kind) + (8 if pref and re.search(pref, m, re.I) else 0))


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


AUTO_NAMES = ["auto"] + [f"auto-{k}" for k in KINDS if k != "general"]
MAX_AUTO = 8


def _candidates(db, want: str, payload: dict | None = None) -> tuple[list[tuple[dict, str]], str]:
    """-> (providers+models to try in order, kind). "auto" reads the request to pick the kind; "auto-code" / "auto-fast" ... force it."""
    ps = [p for p in providers(db) if p["has_key"]]
    want = (want or "auto").strip()
    if want == "auto" or want == "" or want.startswith("auto-"):
        kind = want[5:] if want.startswith("auto-") and want[5:] in KINDS else classify(payload or {})
        paid_ok = allow_paid(db)
        scored = []
        for n, p in enumerate(ps):
            if p["tier"] == "paid" and not paid_ok:
                continue  # money is spent only when you switched "paid bhi" on
            try:
                m = _auto_model(p, kind)
            except GwError:
                continue
            scored.append((-(model_score(m, kind) + (3 if p["tier"] == "free" else 0)), n, p, m))
        scored.sort(key=lambda x: (x[0], x[1]))
        return [(p, m) for _, _, p, m in scored[:MAX_AUTO]], kind
    if "/" in want:
        pid, _, model = want.partition("/")
        hit = [p for p in ps if p["id"] == pid]
        if hit:
            return [(hit[0], model)], "named"
    return [(p, want) for p in ps if want in (_models.get(p["id"], (0, []))[1] or [want])], "named"  # a bare model name: providers that list it (or unknown yet)


def chat(db, payload: dict) -> dict:
    """OpenAI chat-completions in, OpenAI response out. Tries the candidates in turn; rate-limited/failed providers rest for a while."""
    cands, kind = _candidates(db, str(payload.get("model", "auto")), payload)
    if not cands:
        raise GwError("Koi provider ready nahi: AI Gateway page par kam se kam ek key daalo (paid provider ke liye 'paid bhi chalao' bhi ON karo).", 503)
    errs = []
    for p, model in cands:
        if _cool.get(p["id"], 0) > time.time():
            errs.append(f"{p['name']}: abhi aaram par (limit)")
            continue
        body = {k: v for k, v in payload.items() if k != "stream"}
        body["model"] = model
        try:
            r = _http().post(p["base"] + "/chat/completions", headers=_headers(p["key"], p["id"]), json=body, timeout=90)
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
                data["x_gateway_kind"] = kind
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
        return {"data": [{"id": n} for n in AUTO_NAMES] + [{"id": m["id"]} for m in ms]}
    finally:
        db.close()


# ---- keys travel to the Render server (it has its own database and runs the agents there) ----------------------------------------------
def fingerprint(db) -> str:
    raw = json.dumps({"k": {p["id"]: p["key"] for p in providers(db) if p["has_key"]}, "c": custom_list(db), "b": base_overrides(db), "p": allow_paid(db)}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def export(db) -> dict:
    return {"keys": {p["id"]: p["key"] for p in providers(db) if p["has_key"]}, "custom": custom_list(db), "bases": base_overrides(db), "paid": allow_paid(db)}


def import_(db, data: dict) -> int:
    items = [c for c in (data.get("custom") or []) if isinstance(c, dict) and re.fullmatch(r"c[0-9a-f]{6}", str(c.get("id", ""))) and str(c.get("base", "")).startswith("http")][:MAX_CUSTOM]
    S.set_value(db, "aigw_custom", json.dumps([{"id": c["id"], "name": str(c.get("name", ""))[:40], "base": str(c["base"])[:300]} for c in items]))
    known = {x[0] for x in PRESETS}
    bases = {k: v[:300] for k, v in (data.get("bases") or {}).items() if k in known and isinstance(v, str) and v.startswith(("http://", "https://"))} if isinstance(data.get("bases"), dict) else {}
    S.set_value(db, "aigw_bases", json.dumps(bases))
    S.set_value(db, "aigw_allow_paid", "true" if data.get("paid") is True else "false")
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
