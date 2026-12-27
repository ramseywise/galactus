from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from langchain_core.runnables import RunnableConfig

from agents.rag_agent.graph import build_graph
from agents.rag_agent.nodes.retrieve import retrieve_node
from agents.rag_agent.schema import ChatRequest, ChatResponse, RetrievalRequest, RetrievalResponse
from agents.rag_agent.settings import settings
from agents.route_guard import AuthName, route_guard
from spend import SpendRefused

log = logging.getLogger(__name__)
_graph = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _graph
    if not Path(settings.rag_vectordb_path).exists():
        print(
            f"Warning: {settings.rag_vectordb_path} does not exist yet — "
            "run `make rag-corpus-ingest` before sending requests."
        )
    _graph = build_graph()
    yield


app = FastAPI(title="rag_agent", lifespan=lifespan)

try:
    from integrations.n8n_webhook import router as n8n_webhook_router

    app.include_router(n8n_webhook_router)
except ImportError:
    pass  # include_n8n_webhook=false — integrations/ wasn't scaffolded

try:
    from fastapi.middleware.cors import CORSMiddleware

    from middleware.auth import get_current_user_id
    from middleware.settings import settings as auth_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=auth_settings.backend_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # The auth the guarded routes below run first. Without it the split-service
    # backend accepts unauthenticated calls and middleware/auth.py ships as
    # documentation nothing executes (AIT-51). With Supabase unconfigured it
    # answers 503, or serves DEV_USER_ID when AUTH_DISABLED=1 (local dev).
    chat_auth: Callable[..., Any] | None = get_current_user_id
    chat_auth_name: AuthName = "session"
except ImportError:
    # frontend_backend_topology != split_service — middleware/ wasn't scaffolded, so
    # there is no sign-in: the routes are still rate-limited, and the enumeration test
    # lists them as served without sign-in. Put this app behind an authenticating
    # gateway, or add middleware/, before exposing it.
    chat_auth = None
    chat_auth_name = "none"


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


# Calls the model: "spend", so it refuses (503) when the limiter cannot run.
@app.post(
    "/chat",
    response_model=ChatResponse,
    dependencies=route_guard("rag.chat", kind="spend", auth=chat_auth, auth_name=chat_auth_name),
)
async def chat(request: ChatRequest) -> ChatResponse:
    assert _graph is not None
    config: RunnableConfig = {"configurable": {"thread_id": request.thread_id}}
    result = _graph.invoke({"message": request.message}, config)
    return ChatResponse(
        message=result["answer"],
        sources=result.get("sources", []),
        confidence=result.get("confidence", 0.0),
    )


# No answer synthesis, but the query is embedded, which can be a paid call: guarded
# as "spend" so it fails closed too.
@app.post(
    "/api/v1/retrieval",
    response_model=RetrievalResponse,
    dependencies=route_guard(
        "rag.retrieval", kind="spend", auth=chat_auth, auth_name=chat_auth_name
    ),
)
async def retrieval(request: RetrievalRequest) -> RetrievalResponse:
    """Retrieval only — no answer synthesis. This is the endpoint the project's
    MCP server (mcp/<slug>) search tool calls into — see
    .claude/skills/mcp-builder/SKILL.md's "Consuming your server" section for
    the client side of this same integration."""
    result = retrieve_node({"message": request.query})
    return RetrievalResponse(
        sources=result.get("sources", []),
        context="\n\n---\n\n".join(result.get("context_snippets", [])),
        confidence=result.get("confidence", 0.0),
    )


@app.exception_handler(SpendRefused)
async def spend_refused_handler(request: Request, exc: SpendRefused) -> JSONResponse:
    """A paid call was refused before it left (spend/ledger.py): 503 with the reason
    (`spend_cap_reached`, `spend_unavailable`) or 409 `duplicate_request`."""
    log.warning("spend.refused", extra={"code": exc.code, "path": request.url.path})
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.code})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": "Internal error"})
