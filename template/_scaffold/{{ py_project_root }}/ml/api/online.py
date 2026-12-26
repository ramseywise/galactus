"""Online scoring endpoint: `POST /score`, behind the same skew guard as batch.

Boundary notes (`app-boundaries.md`):

- Crossings: the inbound request, the reply, configuration (model path, token, caps)
  and logs. No outbound requests, so section 4 does not apply.
- Auth: `token` from the closed set `token | none`; this app has no `none` route. The
  route is internal, not public. Enforced by `auth.require_token`.
- Limits: a row cap (`ML_SERVE_MAX_ROWS`), a string-length cap, and a byte cap on the
  body (`ML_SERVE_MAX_BODY_BYTES`, counted while reading; a declared length over the
  cap is refused before reading). There is no rate limit: this is a read path with no
  spend or write, so that is a stated decision, not an omission.
- Errors: a skewed input is 422 naming columns, never values; validation errors carry
  `loc` and `type` only. Anything else is a bare 500 `internal error`, logged with the
  traceback. A model that cannot load stops the app at startup, so the only request-
  time 503 is the unconfigured token.
- One row cannot show a meaningful null rate, so the online path applies the null rule
  per column of the stored contract (a column with no nulls in training refuses a
  null); an all-null column is only caught in batch.

Every reply carries `model_version` and `calibrated`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.concurrency import run_in_threadpool

from ml.api.auth import require_token
from ml.api.predict import ScoringService
from ml.config import ServeSettings
from ml.persistence import SchemaMismatchError

logger = logging.getLogger("ml.api.online")

_Cell = Annotated[str, StringConstraints(max_length=1000)] | int | float | bool | None


class ScoredRow(BaseModel):
    probability: float
    decision: str
    threshold: float | None
    calibrated: bool


class ScoreReply(BaseModel):
    model_version: str
    scores: list[ScoredRow]


def _issues(errors) -> list[dict]:
    """`loc` and `type` only: pydantic's `input` and `msg` can echo what was sent."""
    return [{"loc": [str(p) for p in e["loc"]], "type": e["type"]} for e in errors]


def create_app(model_path: Path | str | None = None) -> FastAPI:
    """Build the app. Raises (so the process does not start) when the model path is unset,
    the artifact or its sidecar is missing or altered, or the sidecar has no stored contract."""
    settings = ServeSettings()
    path = model_path if model_path is not None else settings.model_path
    if path is None:
        raise RuntimeError("no model path: pass one or set ML_SERVE_MODEL_PATH")
    service = ScoringService.from_artifact(path)  # also refuses a sidecar with no contract

    token = settings.token.get_secret_value() if settings.token is not None else None
    if token is None or not token.strip():
        logger.warning("ML_SERVE_TOKEN is not set; every request will be answered 503")

    features = list(service.metadata.feature_names)
    max_body = settings.max_body_bytes

    class ScoreRequest(BaseModel):
        model_config = ConfigDict(extra="forbid")
        rows: list[dict[str, _Cell]] = Field(min_length=1, max_length=settings.max_rows)

    app = FastAPI(title="ml scoring", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.serve_token = token
    app.state.service = service

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": _issues(exc.errors())})

    @app.exception_handler(Exception)
    async def _internal(_: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled error in /score", exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "internal error"})

    @app.post("/score", response_model=ScoreReply, dependencies=[Depends(require_token)])
    async def score(request: Request) -> ScoreReply:
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > max_body):
            raise HTTPException(status_code=413, detail="request too large")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > max_body:
                raise HTTPException(status_code=413, detail="request too large")
        try:
            parsed = ScoreRequest.model_validate_json(bytes(body))
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_issues(exc.errors())) from None

        unknown = sorted({k for row in parsed.rows for k in row} - set(features))
        if unknown:
            raise HTTPException(status_code=422, detail=f"unknown column(s): {unknown[:10]}")
        incomplete = sorted({k for row in parsed.rows for k in features if k not in row})
        if incomplete:
            raise HTTPException(status_code=422, detail=f"missing column(s): {incomplete[:10]}")

        try:
            decisions = await run_in_threadpool(
                service.score, pd.DataFrame(parsed.rows, columns=features)
            )
        except SchemaMismatchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return ScoreReply(
            model_version=service.model_version,
            scores=[
                ScoredRow(
                    probability=d.probability,
                    decision=d.decision,
                    threshold=d.threshold,
                    calibrated=d.calibrated,
                )
                for d in decisions
            ],
        )

    return app
