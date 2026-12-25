"""Bearer-token guard for the online endpoint.

The token comes from `ML_SERVE_TOKEN` (config, not a model argument; the caller
cannot grant it). The AI side's Supabase JWT check does not fit a service token, so
the ML side has this small dependency instead.

- Unset, empty or whitespace token: every request is answered 503. A check that
  cannot run never widens access (contract 6).
- Missing header, wrong scheme, empty bearer value, a value that does not encode, or
  a wrong value: 401. Never 500.
- The token is compared with `hmac.compare_digest` and never appears in a log or an
  error body.
"""

from __future__ import annotations

import hmac

from fastapi import HTTPException, Request


def require_token(request: Request) -> None:
    configured = getattr(request.app.state, "serve_token", None)
    if configured is None or not configured.strip():
        raise HTTPException(status_code=503, detail="service not configured")

    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value:
        raise HTTPException(status_code=401, detail="unauthorized")
    try:
        accepted = hmac.compare_digest(configured.encode("utf-8"), value.encode("utf-8"))
    except (UnicodeError, TypeError):
        accepted = False
    if not accepted:
        raise HTTPException(status_code=401, detail="unauthorized")
