# core/outbound: the outbound read guard

`safe_get(url, policy, *, approval, source_id)` is the one way template code reads a
remote host on a source's behalf. Per hop, in order: parse once; check userinfo, scheme and
the allow-list; refuse encoded dots, slashes and backslashes in the raw path; ask the stored
approval (before any DNS lookup); resolve once; check every address; dial the checked IP
with the name kept for SNI and `Host`; follow redirects by hand; cap size and time.

## Threat model

The guard holds only while no model-reachable tool exposes raw HTTP or code execution.
In-process code that imports `httpx` can dial without it. `web_research.research` is a known
unguarded path. The three integrations are unguarded. A static scan
(`tests/unit/outbound/test_outbound_scan.py`) fails when a tool entry reaches a raw client.

## Approval

A read of a configured, allow-listed host still needs a stored approval the requester cannot
grant (record scope: requester, source, normalised host, path prefix on a segment boundary).
`safe_get` enforces it. `bridge.py` adapts an async store to the sync check: a dedicated loop
thread with a timeout; a timeout or store error refuses; called inside a running loop it
raises `BridgeInEventLoop`, so wrap the source run in `asyncio.to_thread`. The adapter is
built per session. It is not wired to a store in this template.

## Limits to know

- Defaults are guesses, not measurements: 5 attempts per page, 50 retries per run, 10 requests
  per second, 5 MiB, 10 s timeout, 3 hops, 300 s per run.
- No keep-alive reuse: a new connection and TLS handshake per request.
- Sync only.
- `_network_backend_factory` and `_ssl_context_factory` are test seams; code with runtime
  access to the module can still replace them.
- Side effects at import: the `httpx` logger drops "HTTP Request:" lines (they carry the
  query) and the `httpcore` logger is raised to WARNING (its debug trace carries Location).
- Exhausted retries end the run with `RetriesExhausted`, a refusal; no mark is proposed.
