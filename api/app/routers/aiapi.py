"""The AI gateway's OpenAI-compatible address (v24.48): /aiapi/v1/models and /aiapi/v1/chat/completions. Without the gateway token it answers 404 (looks absent)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from ..services import aigw

router = APIRouter(prefix="/aiapi/v1")


def _auth(request: Request):
    app, ip = request.app, (request.client.host if request.client else "unknown")
    if app.state.limiter.blocked(ip):
        return JSONResponse({"error": {"message": "too many attempts"}}, status_code=429)
    sent = request.headers.get("authorization", "")
    sent = sent[7:] if sent.lower().startswith("bearer ") else request.headers.get("x-api-key", "")
    db = app.state.database.SessionLocal()
    try:
        ok = aigw.token_ok(db, sent.strip())
    finally:
        db.close()
    if not ok:
        app.state.limiter.fail(ip)
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return None


@router.get("/models")
def list_models(request: Request):
    if (bad := _auth(request)) is not None:
        return bad
    db = request.app.state.database.SessionLocal()
    try:
        ms, errs = aigw.all_models(db)
    finally:
        db.close()
    return {"object": "list", "data": [{"id": n, "object": "model", "owned_by": "gateway"} for n in aigw.AUTO_NAMES] + [{"id": m["id"], "object": "model", "owned_by": m["provider"]} for m in ms], "problems": errs}


@router.post("/chat/completions")
async def chat(request: Request):
    if (bad := _auth(request)) is not None:
        return bad
    try:
        payload = await request.json()
        assert isinstance(payload, dict) and isinstance(payload.get("messages"), list)
    except (ValueError, AssertionError):
        return JSONResponse({"error": {"message": "messages list chahiye"}}, status_code=400)
    db = request.app.state.database.SessionLocal()
    try:
        data = aigw.chat(db, payload)
    except aigw.GwError as e:
        return JSONResponse({"error": {"message": str(e)}}, status_code=e.status)
    finally:
        db.close()
    if payload.get("stream"):
        return Response(aigw.to_sse(data), media_type="text/event-stream")
    return data
