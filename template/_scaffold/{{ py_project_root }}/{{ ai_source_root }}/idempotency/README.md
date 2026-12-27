# idempotency

Opt-in (`include_idempotency`). One paid call per `Idempotency-Key`: the key is claimed in
the database before the call, a repeat replays the first response.

- Storage: table `idempotency_claims` in the spend ledger's sqlite file (`SPEND_DB_PATH`).
  One writer per host, same caveat as `spend/`.
- `claim` / `complete` / `release` / `touch` in `claims.py`; `run_idempotent` and
  `arun_idempotent` wrap one unit of work; `@idempotent` wraps an async FastAPI handler
  that declares a `fastapi.Request` parameter and returns a JSON-serialisable value.
- No header, no claim: opt-in per request. The shipped routes are not decorated; apply
  `@idempotent` to the route you want, under the same `route_guard`.
- Store unreadable: `ClaimRefused`, 503 `idempotency_unavailable`, the paid call never runs.
  Another request still running past `IDEMPOTENCY_WAIT_S`: 409 `idempotency_in_progress`.
- A claim goes stale after `IDEMPOTENCY_STALE_S` (900) without a refresh; a live winner
  refreshes it every `SPEND_HEARTBEAT_S`, so only a dead holder's claim is taken over.
- The key is scoped to nothing: two callers sending the same key share one answer. Mint
  keys per caller (for example prefix with the user id) before use on a multi-user route.
