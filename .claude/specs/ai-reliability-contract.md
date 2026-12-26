# AI Reliability Contract — Conventions

**Durable question:** What must every project built from this template do when a model call, a tool, a spend limit, a client or an approval goes wrong, and how can a project show that it does?

*Policy statements, not a library. Galactus, Kiez and Librarian each implement them in their own runtime. Each policy points to the section that says it in detail, and carries one conformance check: a test description a project runs against its own implementation. The implementing PRs write the test code. Decided 2026-12-26 on galactus#81.*

Each check below names its inputs and the outcome you can observe from outside (a status, a log line, a call count, a stored row). A check that needs a particular framework to run is badly written.

---

## 1. Error categories and retryability

**Rule.** Keep these classes apart: provider failure, rate limit, timeout, refusal, invalid tool call, and a defect in our own code. Only provider failures, rate limits and timeouts are retried. A defect in our own code is raised and logged, never retried and never sent to a fallback model.
**Detail.** `agent-reliability.md §1` (the table, including "Defect in our own code"), `§2`, `§6a`.
**Conformance check.** Make the model client raise (a) a 429, (b) a 503, (c) a refusal, and make our own code raise `KeyError`. Expect the call count against the provider to be more than 1 for (a) and (b), exactly 1 for (c) and for the `KeyError`, no fallback model called for (c) or the `KeyError`, and an error log with the run id for the `KeyError`.
**Implemented by.** galactus#72 (item 1 in the spec, rest in code), #77; kiez#47 item 3; librarian#256.

## 2. One deadline per request

**Rule.** A request has one deadline, set from the caller's own time limit. Every retry, fallback and tool call spends from it. When it passes, the request ends with `timed_out` and any partial result flagged as partial.
**Detail.** `agent-runtime.md §3a`; the worked arithmetic in `agent-reliability.md §6a`.
**Conformance check.** Set the deadline to 10 s and make three models each hang. Expect the request to end within about 10 s (not 3 times the per-model timeout), termination reason `timed_out`, and no provider call started after the deadline.
**Implemented by.** galactus#72, #77, #80; kiez#47 item 2; librarian#256.

## 3. Tool errors stay errors

**Rule.** A failed tool call, including an unknown tool and a tool that raised, is returned as an error (`is_error: true`, or `ToolError` on an MCP server) with the same message text, and is logged once. A success body that carries a rate-limit or quota message is classified as transient before the model sees it.
**Detail.** `agent-reliability.md §1` (the bullet under the table), `§7`; `agent-tools.md`.
**Conformance check.** Call a tool with a bad argument, call an unknown tool name, and call a tool whose body returns "rate limit exceeded" with no error flag. Expect the first two to come back with the error flag set and the original message text, one log line each, and the third to be classified transient (retried, or reported as an error) and not passed to the model as ordinary evidence.

Python conformance test: `template/mcp/{{ py_mcp_server_slug }}/tests/test_server.py.jinja::test_backend_failure_is_an_error_result` (raises `ToolError`; the client sees `is_error` with the same text). The TypeScript twin (`isError: true`) has no executable test yet; it is compile-checked only.

**Implemented by.** galactus#72.4, #77.3; librarian#251 item 1.

## 4. Spend reservations and settlement

**Rule.** Reserve before the paid call, under a unique request id; settle or release exactly once afterwards. An abandoned reservation expires or is recovered by a sweep. If the cap or the reservation store cannot be read, the paid call is refused (contract 6).
**Detail.** `app-boundaries.md §3.1` (spend fails closed), `§5.2`, `§5.6`; `agent-safety.md §5a`; idempotent paid calls in `agent-reliability.md §3`.
**Conformance check.** (a) Reserve with the same request id twice: expect one reservation and one paid call. (b) Settle twice, then settle after release: expect the ledger to change once. (c) Reserve and then kill the process before settling: expect the reservation gone or recovered after its expiry, and the cap restored. (d) Make the spend store unreadable: expect refusal (503 or equivalent) and zero provider calls.
**Implemented by.** galactus#78; kiez#43, kiez#47; librarian#257.

## 5. Cancellation propagation

**Rule.** When the client disconnects, the abort reaches the in-flight model call and any tool call, and the server stops reading the stream.
**Detail.** `agent-runtime.md §3a` (abort signal); `agent-voice.md §4` for the duplex case.
**Conformance check.** Start a streaming request against a fake model that records whether it saw an abort. Drop the client connection mid-stream. Expect the fake to see the abort within a short bound (1 s), no further chunks read, and the run logged as `cancelled`.
**Implemented by.** galactus#79; kiez#47 item 1.

## 6. Eval failures never become ordinary scores

**Rule.** A grader that errored, timed out or abstained is counted as such, never as 0 or 1. Ungraded examples are reported beside the score. A report states trial count, held-out status, judge calibration, any spend stop (the run is then marked incomplete) and uncertainty.
**Detail.** `agent-eval.md §7` (only heuristic or calibrated graders gate), `§9` (graders can abstain); `agent-uncertainty.md §2`. Eval model clients use the same timeout and retry budget as production (`template/llm/llm_kit.py`).
**Conformance check.** Run a 10-example eval where the grader raises on 3 examples. Expect the report to show 7 graded and 3 ungraded, a score computed over the 7 and labelled with that denominator, and a failing exit if the ungraded share is above the configured limit. Then fail 3 provider calls in a row on a paid run and expect it to stop and report `incomplete`. Finally, read the report: expect trial count, held-out status, judge calibration and an uncertainty figure, each present or explicitly `not reported`, never absent.
**Implemented by.** galactus#80, #47, #51, #54; kiez#32, #41, #47 items 4 and 5; librarian#245.

## 7. Human approval boundaries

**Rule.** A paid action or a production change needs a stored approval that the requester cannot grant (contract 2): exact arguments, single use, expiry, bound to a version, approver is not the requester. The agent and any session it drives cannot approve its own proposal.
**Detail.** `agent-safety.md §5` ("Approval is a stored record, not a flag"); `agent-uncertainty.md §3`.
**Conformance check.** Propose an action as session A. Try to approve it as session A, with changed arguments, after expiry, and a second time after a valid approval by session B. Expect all four to be rejected and the action to run zero times, then expect the valid approval to run it exactly once.
**Implemented by.** galactus#78 and #74 (paid actions, workflows); kiez#43; librarian#257.

---

## Conflicts

- `agent-safety.md §5` Phase 1 has the model set `confirm: true`; it already carries its own `Conflict — resolved (CLAUDE.md order, step 2)` note, and §7 here follows it.
- `agent-reliability.md §2` retry counts against `llm_kit.py`'s SDK retry default: resolved there, next to the loser (step 4). No other existing text contradicts a policy here.

## Not verified

- `tests/docs/test_reliability_contract.py` checks shape and pointers only (sections, labels, resolvable `§` references, implementing issues, README row). No runtime has run any conformance check; each implementing issue adds its own, and the red run is recorded there.
- The Kiez and Librarian issue lists are taken from the #81 table and issue bodies read on 2026-12-26; the exact mapping of each issue item to a policy was not confirmed with their owners.
- The spend-reservation expiry period and the ungraded-share limit are left to each project; no default is proposed.
- `ToolError` is imported from `fastmcp.exceptions` and runs under the `>=4.2,<5` floor (`test_server.py`, 3 passed on a copier render); 2.x and 3.x are not tested.
- The TypeScript MCP tool's `isError: true` reaching a real client is unrun (no TS test runner in the template).
