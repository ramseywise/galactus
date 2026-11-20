# App Boundaries — Conventions

**Durable question:** Where does data cross a trust line in this application, and for each crossing: who is allowed, what shape is accepted, what is the limit, and what happens when the check itself cannot run?

*Distilled from refactoring two applications on 2026-11-17 (see Worked examples). Applies to any design that has an HTTP surface, whether or not an agent sits behind it. The agent-side boundaries (tool inputs, injection, approvals) stay in `agent-safety.md`; this spec is the application around them, and the two meet at the zone table in `agent-safety.md §2`.*

---

## 1. Name every crossing first

Before writing a route, list the crossings the design has. Each row below is a place a rule in this spec applies; a row the design lacks is stated as absent, not skipped.

| Crossing | Rules |
|---|---|
| Inbound request (browser, other service, cron, webhook) | §2, §3 |
| Reply to the client, including errors | §2 |
| Outbound request to a URL someone else influences | §4 |
| Configuration and environment | §5 |
| Logs, traces, error text | §5 |
| Model and tool surfaces | `agent-safety.md §2`, `agent-tools.md` |

The reason: a boundary nobody listed is a boundary nobody checked, and the review that finds it finds it in production.

## 2. Inbound routes

1. **One entry shape per route.** Every handler is declared with the same fields: name, auth, limit scope, input schema, handler. Auth is one value from a closed set (for example `approved | admin | user | none`), never an inline check that can be forgotten. *Reason: the checks all started as the same six lines pasted into each handler, and a paste that is missing is invisible.*
2. **A test enumerates the routes and fails on an undeclared one.** It walks the route tree, requires each handler to carry a guard or sit on an explicit public list with a one-line reason, fails on a stale list entry, and fails on a listed route that already guards itself. *Reason: a middleware that lets everything through makes a forgotten guard silent; only an enumeration notices an absence.*
3. **State what the enumeration cannot see** in the test's header (a guard called but ignored, a guard behind a branch, a guard in a helper). *Reason: a check that does not name its limits is read as stronger than it is (`verification.md §3`).*
4. **A public route is a decision with a reason**, and public routes still carry a limit or say why not. *Reason: "public by design" is the usual cover for "nobody looked".*
5. **Schemas on both sides of the wire, types inferred from them.** The server parses every body and query with a schema before the handler runs. The client parses every reply with a schema, and the client's types are inferred from those schemas, not written by hand beside them. A reply that does not fit is a typed error with a kind (`http`, `json`, `shape`) that takes the ordinary error path. This includes WebSocket and stream messages. *Reason: a hand-written type is a claim about the server; a schema is a check of it, and the two drift silently.*
6. **Unknown keys on a request are rejected or dropped by a stated rule**, and every array and string in a request schema has a maximum. *Reason: an unbounded field is the cheapest way to make the server do work.*
7. **One error shape, and no exception text to clients.** Anything a handler throws is logged server-side with its cause and answered with a generic message and status. A catch-all handler exists at the app level as well, for what no route caught. Validation failures may carry field-level issues; internal failures never carry a message, path, query or stack. *Reason: exception text leaks structure, and two error shapes mean the client handles one of them wrongly.*
8. **Body size is counted in bytes as received.** Refuse on a declared length above the cap without reading, and also count the bytes actually read, because the header can be absent or wrong; abandon the stream at the first chunk over the cap. Characters or UTF-16 units are not bytes. *Reason: a cap on the header alone, or on characters, is a cap on what honest clients send.*
9. **A schema or contract change is additive within a release** (new optional field, new route) so an old client and a new server, or the reverse, still talk. *Reason: the client and server never deploy at the same instant (`agent-architecture.md` schema evolution rule, same reasoning).*

## 3. Limits

1. **Every limit states which way it fails when it cannot be checked.** Spend limits and write limits **fail closed** (refuse, 503: a cap that cannot be checked is not a cap). Read limits **fail open** (allow, log at error level with `fail="open"`). Auth-attempt limits fail open to a weaker per-process guard rather than to nothing, and say so. *Reason: closed on a read means the database being down also takes the read path down; open on spend means the same outage becomes an unbounded bill.*
2. **A limit that fails open is logged with an alertable event name**, and the design names who is watching that event. *Reason: a silent open limit is no limit.*
3. **Windows are justified by how the client calls the route**, in a comment beside the number: a page load is one call per route, a debounced pan is at most N a minute, a person typing sends a few messages a minute. The caller window is the tight one; the per-address window is wider because many people share an address. *Reason: a number with no derivation cannot be revised when the client changes.*
4. **Count after auth**, so refused requests do not spend a caller's budget; key by account where there is one, by a salted hash of the address otherwise, and never store the raw address. *Reason: otherwise one attacker burns a victim's budget, and the table becomes a log of addresses.*
5. **Per-route scopes, not one shared counter.** *Reason: a page that loads six routes should not spend one budget six times.*
6. **A per-process limit across N workers is N times the limit**; accept that in writing or count in the shared store. *Reason: it is true either way, and only one of the two is honest.*

## 4. Outbound requests

For any request to a URL that a user, a third-party dataset, a feed, a redirect or an environment value can influence:

1. **Resolve the host once, in our code, and check every address.** Refuse loopback, private, link-local, multicast, unspecified, reserved and anything not globally routable; judge IPv4-mapped IPv6 as the IPv4 address; refuse if any resolved address is bad. *Reason: cloud metadata and internal services sit at addresses a hostile URL can name.*
2. **Connect to the address that was checked, keep the original name for Host and TLS (SNI and certificate check).** *Reason: a second lookup by the connection layer is the window a rebinding DNS server uses.*
3. **Follow redirects by hand and re-check every hop**, with a hop limit. *Reason: the first URL being public says nothing about where it sends you.*
4. **Ignore environment proxies for these clients.** *Reason: through a proxy the proxy resolves the name and the check never sees the address.*
5. **Allowing private addresses is a named, explicit setting**, off by default, all-or-nothing per client, one setting per client kind. *Reason: a legitimate internal target exists, and an unnamed bypass becomes the default.*
6. **Every outbound call has a timeout and a size cap on what it reads.** *Reason: `typescript.md` and `python.md` already forbid the first; the second is the same hang, spent on memory.*
7. **Test with a fake resolver and a fake transport**, with cases for a private literal, a name that resolves to one, a mixed answer, a redirect to a private address, and a name that changes its answer between calls. *Reason: the guard is untested code until a hostile case has failed it (`verification.md §7`).*

## 5. Configuration, endpoints and secrets

1. **A configurable endpoint is checked against an allow-list**: scheme (https), host pattern, and a single named override for local development that is ignored in production. Error text names the variable, never its value. *Reason: the client sends credentials to whatever the variable names, and a typo or a poisoned environment is a stranger.*
2. **Missing configuration must never destroy state or widen access.** An absent or empty admin allow-list keeps existing roles and promotes nobody; it does not demote everyone and does not promote everyone. An unset limit means the documented default, not unlimited, unless "unlimited" is the documented value. Model this as a pure decision function with three outcomes (grant, deny, keep) and test the unconfigured case. *Reason: a misconfigured deploy is the most common incident, and the damage should be limited to "nothing changed".*
3. **Warn once, loudly, in production, when a safety-relevant setting is unset.** *Reason: "keep" is safe but silent, and silent is how it stays unset.*
4. **Validate configuration at load.** A negative budget or an unsatisfiable setting fails startup, not the one request that hits it (`proto-harden` §6). *Reason: a typo should fail the deploy.*
5. **Secrets never reach logs, traces, error text, URLs or client bundles.** Redact by field name at the logger, not at each call site; never put a secret in a query string; the server-only variable prefix rules in `typescript.md` apply. *Reason: a leaked log line is not revocable by deleting it (`logging.md`).*
6. **Fail the safe way by default and say which way that is** wherever a dependency (database, flag service, auth provider) can be down: auth lookup failing is a 503, not an anonymous pass. *Reason: "I could not tell who this is" must not become "anyone".* (`agent-uncertainty.md`: not-knowing is a state, not a pass.)

---

## Stack notes

**TypeScript (Next.js route handlers, zod).** One `route({ name, auth, feature, limit, schema, handler })` wrapper exports each method; it runs auth, feature flag, limit, input parse, handler, and a generic 500 in that order. zod schemas live in one file for requests and one for replies; the client helper takes the schema and returns `z.infer`. A proxy or middleware that passes `/api` through makes the enumeration test essential. Bodies are read as a stream and counted in bytes. Server-only modules import `server-only`. Outbound code on Node uses an undici `Agent` whose `lookup` is the pinned, checked lookup, and falls back to the literal-host check only where `node:dns` does not exist (edge runtimes), stated in the file.

**Python (FastAPI, pydantic).** Auth, limits and caps are dependencies (`Depends`) attached to the router or route, so the declaration sits on the route. Request and reply models are pydantic; use `response_model` so a reply cannot carry fields the model omits. `@app.exception_handler(Exception)` is the catch-all and logs with `exc_info`. Rate limits are dependency factories (`compute_rate_limit(group)`) returning a callable, with the fail direction in the docstring. Outbound uses an `httpx` transport that resolves, checks, rewrites the URL host to the checked IP, keeps `Host`, and sets the `sni_hostname` extension, with `trust_env=False`. The route-enumeration test can iterate `app.routes` and inspect each route's dependencies; that test is not demonstrated in the worked examples (see Not verified).

**Mixed repo.** One side owns the schema, and the other gets its types from it, never by retyping. Default: the API side owns it. Python owner: pydantic models are the source, FastAPI emits OpenAPI, and the TypeScript side generates types and zod schemas from that document in a build step, with a CI check that the generated files are current. TypeScript owner: zod is the source, and the Python side holds pydantic models checked against shared example payloads. Whichever side owns it, the client still parses replies at runtime: generated types describe the server's intent, not what arrived. A schema change lands on the owner first, additive within a release (§2.9).

## Worked examples

- kiez (`/Users/ramsey-wise/workspace/kiez/web`): `lib/http.ts` (the `route` wrapper, `readText` byte cap, generic 500); `lib/__tests__/route_guards.test.ts` (enumeration, `PUBLIC` with reasons, stale and redundant entries, limits in its header); `lib/ratelimit.ts` (scopes, windows justified by client calls, fail open, salted address hash); `lib/apiClient.ts` and `lib/responseSchemas.ts` (`ApiError` kinds, inferred types); `lib/modelEndpoint.ts` (allow-list, local override ignored in production); `pipeline/sources/netguard.ts` and `pipeline/sources/http.ts` (resolve, pin, per-hop re-check); `lib/auth.ts` `roleDecision` (grant, deny, keep).
- librarian (`/Users/ramsey-wise/workspace/librarian`): `src/librarian/api/security.py` (`compute_rate_limit` fails open; the spend cap fails closed with 503); `src/librarian/ingest/safe_http.py` (address pinning with SNI kept, `trust_env=False`, named override settings); `src/librarian/api/main.py` (catch-all handler); `app/src/utils/api.ts` and `app/src/schemas/` (zod at the boundary).
- Both are uncommitted working trees; these are paths, not commits. Read them for shape; do not copy blocks.

## When this does not apply

- **A spike or throwaway script** with no network listener: skip §2 to §4, keep §5.5 (no secrets in logs).
- **A CLI-only tool** with no server and no outbound calls to influenced URLs: §2 and §3 do not apply; §4 and §5 still do where it fetches or reads configuration.
- **A prototype before `proto-harden`**: build with one entry shape and the generic error from the first route, since retrofitting is the expensive part; defer the enumeration test, limits and outbound guard to the hardening pass, and record that in the design's Not verified list.
- **A boundary the platform owns** (a managed gateway that enforces auth and limits): say so in the design and still check what the platform does on failure.
- **Internal-only service behind another service's guard**: §2.1 to §2.2 may be satisfied by that guard; name it.

## Not verified

- That the rules hold on a deployed host: both worked examples are unapplied working trees, and neither has been checked on a host.
- The Python route-enumeration test is a proposal; neither example has one.
- The mixed-repo schema ownership recipe is not taken from a worked example.
