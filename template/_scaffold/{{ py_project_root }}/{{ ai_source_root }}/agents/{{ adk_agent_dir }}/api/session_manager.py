"""Per-session ADK Runner management and per-turn SSE event queues.

POST /chat mints a ``request_id``, creates a bounded queue for that turn and starts the
turn as a background task; GET /chat/stream claims the queue by ``request_id`` and
forwards its events. Queues and tasks are keyed by ``request_id`` (not by session), so a
reconnect never drains a previous turn, and the registry binds each id to the principal
that created it. A stream is never created by a GET: the client POSTs first, then opens
the stream, and events produced in between wait in the bounded queue.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from ...streaming import BoundedEventQueue, TurnSink, get_guard
from ..app import app as adk_app
from ..schema import AssistantResponse

log = logging.getLogger(__name__)

# One consumer must claim an entry within this long, and a stream may be idle this long.
CLAIM_TIMEOUT_S = 30.0
STREAM_IDLE_TIMEOUT_S = 30.0
_REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")


class SessionOwnershipError(Exception):
    """The session_id belongs to another principal."""


@dataclass
class _Session:
    runner: Runner
    principal: str


@dataclass
class Turn:
    request_id: str
    principal: str
    session_id: str
    queue: BoundedEventQueue
    sink: TurnSink
    task: asyncio.Task | None = None
    claimed: bool = False
    reaper: asyncio.Task | None = field(default=None, repr=False)


class SessionManager:
    def __init__(self) -> None:
        self._sessions: dict[str, _Session] = {}
        self._turns: dict[str, Turn] = {}
        self._session_svc = InMemorySessionService()

    # -- sessions -------------------------------------------------------
    async def get_or_create(self, session_id: str, principal: str) -> _Session:
        existing = self._sessions.get(session_id)
        if existing is not None:
            if existing.principal != principal:
                raise SessionOwnershipError(session_id)
            return existing
        try:
            await self._session_svc.create_session(
                app_name=adk_app.name,
                user_id=principal,
                session_id=session_id,
            )
        except Exception:
            log.debug("adk-session-precreate-skipped", exc_info=True)
        runner = Runner(
            app_name=adk_app.name,
            agent=adk_app.root_agent,
            session_service=self._session_svc,
        )
        self._sessions[session_id] = _Session(runner=runner, principal=principal)
        return self._sessions[session_id]

    # -- turns ----------------------------------------------------------
    async def start_turn(self, session_id: str, message: str, principal: str) -> str:
        """Create the per-turn queue and task. The id is minted here, never taken from a client."""
        session = await self.get_or_create(session_id, principal)
        request_id = uuid.uuid4().hex
        queue = BoundedEventQueue()
        turn = Turn(
            request_id=request_id,
            principal=principal,
            session_id=session_id,
            queue=queue,
            sink=TurnSink(queue, get_guard(), cancel=lambda: self._cancel(request_id)),
        )
        self._turns[request_id] = turn
        turn.task = asyncio.create_task(self.run_turn(turn, session, message))
        turn.reaper = asyncio.create_task(self._reap_unclaimed(turn))
        return request_id

    def claim(self, request_id: str, session_id: str, principal: str) -> Turn | None:
        """One consumer, same principal. Unknown, foreign, claimed and malformed all look alike."""
        if not _REQUEST_ID.match(request_id):
            return None
        turn = self._turns.get(request_id)
        if (
            turn is None
            or turn.claimed
            or turn.principal != principal
            or turn.session_id != session_id
        ):
            return None
        turn.claimed = True
        return turn

    def drop(self, request_id: str) -> None:
        turn = self._turns.pop(request_id, None)
        if turn is None:
            return
        for t in (turn.task, turn.reaper):
            if t is not None and not t.done() and t is not asyncio.current_task():
                t.cancel()

    def _cancel(self, request_id: str) -> None:
        turn = self._turns.get(request_id)
        if turn is not None and turn.task is not None and not turn.task.done():
            turn.task.cancel()

    async def _reap_unclaimed(self, turn: Turn) -> None:
        await asyncio.sleep(CLAIM_TIMEOUT_S)
        if not turn.claimed:
            log.info("stream.unclaimed_turn_dropped")
            self.drop(turn.request_id)

    async def run_turn(self, turn: Turn, session: _Session, message: str) -> None:
        """Execute one ADK turn, pushing events through the turn's sink."""
        sink = turn.sink
        content = types.Content(role="user", parts=[types.Part(text=message)])
        # A schema-bound agent's partials are a JSON envelope, not prose: forward none.
        bound = _schema_bound_authors(adk_app.root_agent)
        try:
            async for event in session.runner.run_async(
                user_id=session.principal,
                session_id=turn.session_id,
                new_message=content,
                run_config=RunConfig(streaming_mode=StreamingMode.SSE),
            ):
                if getattr(event, "partial", False):
                    if event.author not in bound and event.content and event.content.parts:
                        for part in event.content.parts:
                            # thought text is never a token, guarded render or not
                            if part.text and not getattr(part, "thought", False):
                                sink.token(part.text)
                    continue
                # the final (non-partial) event repeats the partials: no tokens from it
                if event.is_final_response():
                    sink.flush()
                    sink.response(_guard_response(_extract_response(event), sink))
        except asyncio.CancelledError:
            sink.close()
            raise
        except Exception as exc:
            sink.fail(exc)
        finally:
            sink.close()  # never awaits: a full queue with no consumer cannot hang this


def _schema_bound_authors(agent) -> set[str]:
    """Names of every agent in the tree whose output is a structured envelope."""
    found: set[str] = set()
    if getattr(agent, "output_schema", None):
        found.add(agent.name)
    for sub in getattr(agent, "sub_agents", None) or []:
        found |= _schema_bound_authors(sub)
    return found


def _guard_response(data: dict[str, Any], sink: TurnSink) -> dict[str, Any]:
    """message and suggestions pass the guard; source urls are not model prose."""
    guard = sink.guard
    out = dict(data)
    blocked = False
    fields: list[str] = [out.get("message", ""), *out.get("suggestions", [])]
    results = [guard(f) for f in fields]
    if any(getattr(r, "blocked", False) for r in results):
        blocked = True
    out["message"] = results[0].text
    out["suggestions"] = [r.text for r in results[1:]]
    if blocked:
        sink.retract("guard")
    return out


def _extract_response(event) -> dict:
    """Parse the final event into an AssistantResponse dict.

    When a sub-agent has output_schema=AssistantResponse, the model outputs
    JSON. We try to parse it; if it fails we fall back to plain text wrapped
    in a minimal AssistantResponse.
    """
    text = ""
    if event.content and event.content.parts:
        text = "".join(
            p.text for p in event.content.parts if p.text and not getattr(p, "thought", False)
        )

    structured_from_state: dict | None = None
    try:
        state = event._invocation_context.session.state  # type: ignore[attr-defined]
        if "response" in state:
            raw = state["response"]
            if isinstance(raw, dict):
                structured_from_state = raw
            elif isinstance(raw, str):
                structured_from_state = json.loads(raw)
    except Exception:
        log.debug("adk-response-extract-skipped state-read", exc_info=True)

    if structured_from_state:
        try:
            return AssistantResponse(**structured_from_state).model_dump()
        except Exception:
            log.debug("adk-response-extract-skipped state-parse", exc_info=True)

    if text.strip().startswith("{"):
        try:
            parsed = json.loads(text.strip())
            return AssistantResponse(**parsed).model_dump()
        except Exception:
            log.debug("adk-response-extract-skipped text-parse", exc_info=True)

    return AssistantResponse(message=text or "(no response)").model_dump()


session_manager = SessionManager()
