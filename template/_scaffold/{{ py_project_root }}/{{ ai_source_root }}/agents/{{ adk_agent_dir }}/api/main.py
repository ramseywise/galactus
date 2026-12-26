"""Support Assistant Gateway — FastAPI server with SSE streaming.

Endpoints:
  POST /chat            Start an agent turn; returns the server-minted request_id
  GET  /chat/stream      SSE stream for that request_id (token-grain events)
  GET  /health           Health check
"""

from __future__ import annotations

import hmac
import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from fastapi.security import APIKeyHeader  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from ...route_guard import route_guard  # noqa: E402
from ...streaming import (  # noqa: E402
    SENTINEL,
    StreamGuardUnavailable,
    TurnSink,
    encode,
    get_guard,
)
from .principal import current_principal, startup_warnings  # noqa: E402
from .session_manager import (  # noqa: E402
    STREAM_IDLE_TIMEOUT_S,
    SessionOwnershipError,
    session_manager,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

_GATEWAY_API_KEY = os.getenv("GATEWAY_API_KEY", "")
# Local development only: serve without a key when GATEWAY_API_KEY is unset. Without it,
# an unset or misspelled key refuses requests instead of opening /chat to everyone.
_AUTH_DISABLED = os.getenv("AUTH_DISABLED", "").strip().lower() in {"1", "true", "yes"}
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
_MAX_MESSAGE_CHARS = int(os.getenv("MAX_MESSAGE_CHARS", "4000"))


def _require_api_key(key: str | None = Security(_api_key_header)) -> None:
    if not _GATEWAY_API_KEY:
        if _AUTH_DISABLED:
            return
        raise HTTPException(
            status_code=503,
            detail="GATEWAY_API_KEY is not set (set AUTH_DISABLED=1 for local development)",
        )
    if not hmac.compare_digest((key or "").encode(), _GATEWAY_API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")


def _cors_origins(raw: str | None) -> list[str]:
    """CORS_ALLOWED_ORIGINS: a comma-separated list of exact origins.

    Unset or empty allows no cross-origin browser calls: missing configuration never
    widens access (app-boundaries.md section 5.2). "*" stops the app at load, because
    with credentials allowed Starlette answers a wildcard by reflecting whatever Origin
    the request carries, which lets any site call /chat as the signed-in user.
    """
    origins = [o.strip() for o in (raw or "").split(",") if o.strip()]
    if "*" in origins:
        raise ValueError(
            "CORS_ALLOWED_ORIGINS must list exact origins; '*' is refused because "
            "credentials are allowed"
        )
    return origins


_CORS_ORIGINS = _cors_origins(os.getenv("CORS_ALLOWED_ORIGINS"))


@asynccontextmanager
async def _lifespan(app: FastAPI):
    startup_warnings()
    yield


app = FastAPI(title=f"{__package__.split('.')[1]} api", lifespan=_lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

try:
    from integrations.n8n_webhook import router as n8n_webhook_router

    app.include_router(n8n_webhook_router)
except ImportError:
    pass  # include_n8n_webhook=false — integrations/ wasn't scaffolded


class ChatRequest(BaseModel):
    """Extra fields are ignored: a client-sent request_id or user_id changes nothing.
    The id is minted here and the owner is the session principal (contract 3)."""

    session_id: str
    message: str


def _guard_or_503() -> None:
    try:
        get_guard()
    except StreamGuardUnavailable:
        raise HTTPException(status_code=503, detail="stream_guard_unavailable") from None


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found")


@app.get("/health")
async def health():
    return {"status": "ok"}


# Starts a model turn: "spend", so it refuses (503) when the limiter cannot run. The
# stream only reads a turn already paid for: "read". Both check the key first, and a
# refused key is never counted (agents/route_guard.py).
@app.post(
    "/chat",
    dependencies=route_guard("chat", kind="spend", auth=_require_api_key, auth_name="api_key"),
)
async def post_chat(req: ChatRequest, principal: str = Depends(current_principal)):
    """Accept a user message and start an ADK turn as a background task.

    Returns the server-minted ``request_id``. Open GET /chat/stream with it AFTER this
    call: the stream never creates a turn, and events wait in a bounded queue.
    """
    if len(req.message) > _MAX_MESSAGE_CHARS:
        raise HTTPException(
            status_code=400, detail=f"Message exceeds {_MAX_MESSAGE_CHARS} characters"
        )
    _guard_or_503()  # before any model call, queue or task
    try:
        request_id = await session_manager.start_turn(req.session_id, req.message, principal)
    except SessionOwnershipError:
        raise _not_found() from None
    return {"status": "accepted", "request_id": request_id}


@app.get(
    "/chat/stream",
    dependencies=route_guard(
        "chat.stream", kind="read", auth=_require_api_key, auth_name="api_key"
    ),
)
async def stream_chat(
    request: Request,
    session_id: str = Query(...),
    request_id: str = Query(...),
    principal: str = Depends(current_principal),
):
    """SSE stream for one turn (one consumer; unknown, foreign, claimed ids are all 404).

    Events (closed set; see ``agents/streaming.py``):
      data: {"type": "token",    "text": "<delta>"}
      data: {"type": "retract",  "reason": "verifier|guard|stall|replace|error"}
      data: {"type": "response", "data": {<AssistantResponse>}}
      data: {"type": "error",    "code": "internal|stream_overflow|stream_timeout"}
      data: {"type": "done"}
    On ``retract`` label the partial text withdrawn; ``response`` is the final text.
    """
    _guard_or_503()
    turn = session_manager.claim(request_id, session_id, principal)
    if turn is None:
        raise _not_found()
    sink: TurnSink = turn.sink

    async def event_generator():
        idle = 0.0
        try:
            while True:
                try:
                    item = await turn.queue.get(timeout=min(1.0, STREAM_IDLE_TIMEOUT_S))
                except TimeoutError:
                    if await request.is_disconnected():
                        return
                    idle += 1.0
                    if idle >= STREAM_IDLE_TIMEOUT_S:
                        sink.fail(TimeoutError("stream idle"), code="stream_timeout")
                        idle = 0.0
                    continue
                idle = 0.0
                if item is SENTINEL:
                    yield encode({"type": "done"})
                    return
                yield encode(item)
        finally:
            # client left, stream ended or errored: stop the spend and drop the entry
            session_manager.drop(request_id)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
