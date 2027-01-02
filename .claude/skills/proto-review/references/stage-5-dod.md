## Stage 5: DoD Assessment

Assess each item as met / gap / n/a. A repo-specific DoD in `CLAUDE.md` or the plan doc
overrides this default list:

| Item | Met when |
|---|---|
| Tests | New behavior has a test that fails without the change |
| Lint | Read from the Stage 6 gate rows, filled in after the verdict command; do not run it here or file a finding for it |
| Doc parity | Design docs match the implementation: linked paths resolve, described behavior matches what the code does, guarantees are not overclaimed, and the limitations list neither disclaims capabilities that now exist nor omits gaps that remain |
| Config | No new hardcoded tunable that belongs in config or env |
| Errors | New failure paths are handled, not swallowed |
| Seam conformance | Test fakes match the full signature of the port they stand in for, and a contract test pins the real adapter's wire shape independently of the fake (`review-testing` § Seam conformance) |
| Runnable demo | The app starts and serves its demo path outside the test harness (real server, real config). `TestClient` green is not evidence the process runs — configuration knobs, per-request client construction, startup reconciliation of orphaned state, and lock contention only surface under the real process |
| Reversibility | The change can be rolled back without a data migration, or the migration is written |
| Route guards | Where the diff adds or changes an HTTP route: it declares auth, limit and schema in the repo's one entry shape, and the route-enumeration test still passes and was not widened by a new public-list entry without a reason (`app-boundaries.md` §2.1–2.4) |
| Boundary schemas | Where the diff touches an API or message: server parses the input with a schema, the client parses the reply with a schema and takes its types from it, errors carry no exception text, and a limit states its fail direction (`app-boundaries.md` §2.5–2.7, §3.1) |
| Rung stated | The change's report names the highest verification rung reached and lists what sits above it as not verified (`verification.md` §10) |

Gaps become findings with appropriate merge_impact. When a prototype fails several
of these at once, the fix path is `/proto-harden` (the checklist distilled from
`bug/marketing-comms-review-fixes`), then re-review.

If a plan doc exists, also check:
- All plan steps accounted for (from Stage 2)
- Status line present and correct
- Acceptance criteria from the plan/issue met
