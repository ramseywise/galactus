### Altitude split — what belongs in the HTML vs the specs

The design of record and the deep specs are two artifacts at two altitudes. The
rule that decides which content goes where:

> **Does this demonstrate engineering JUDGMENT, or engineering DETAIL?**
> Judgment stays in the HTML. Detail moves to `.claude/specs/`.

**Stays in the design of record (Output 1):**

- System architecture — C1 context, C2 containers, runtime/container view
- Intelligence architecture — what each agent decides, how agents compose
- Lifecycle — the gated state machine (C2.1), who may transition, what blocks
- Data & memory as concept — entity relationships, what is structured vs blob
- Human oversight as a principle — HITL tiering rationale, the approval model
- Provenance as a concept — the audit chain from model output to external effect
- Evaluation philosophy — what is graded, why, the role of deterministic fallback
- Current build state — verified against the tree, not claimed
- Roadmap / delta — the build queue and decision register
- Key architectural decisions — condensed to the claim and its consequence

**Moves to engineering specs (Output 2):**

- Exact SQL schema — `CREATE TABLE` DDL, column types, index definitions
- Individual RLS policies — per-table `USING` / `WITH CHECK` clauses
- HTTP status codes and response shapes — `4xx` / `5xx` semantics per endpoint
- `SELECT ... FOR UPDATE` and locking semantics
- Idempotency implementation — the specific key and the specific guard
- Exact filenames and line numbers
- API payload schemas — field-by-field `{ input, output }` contracts
- Every model field — column names, types, nullability, defaults
- Detailed failure matrix — per-endpoint, per-status-code behaviour
- Exact GitHub issue numbers and milestone assignments
- Migration version numbers and file paths
- Individual test cases with input/output fixtures
- GitHub Action implementation — workflow YAML, job definitions
- MCP resource definitions — tool schemas, handler signatures
- CRM sync conflict rules — field-level merge precedence
- Plugin/extension registration contracts — hook signatures, lifecycle callbacks

**The test in practice.** These are architectural principles — they belong in the
founder-facing document:

- "AI output is a proposal, not a state change"
- "One system of record per operational capability"
- "Realtime is UI synchronization, not the domain event bus"
- "Deterministic fallback exists independently of the model"
- "Provenance follows content through model → proposal → edit → approval → action"

Their *implementations* — the exact column that stores provenance, the SQL that
enforces idempotency, the RLS policy that blocks a direct state write — belong in
the specs. Cut the implementation from the HTML when applying this rule; never cut
the principle in the name of "less technical."

**Plate numbering is not affected.** The C4-derived plate numbers (C1, C2, C3,
C3.<n>, D1-D*n*) are structural — `.plate-head` carries them and specs are
addressed as `C3.<n>`. Do not rename them. The tab bar already permits
plain-language tab *names* (the text after `<span class="tab-mark">`) — use that
for audience-friendly labels rather than changing the numbering scheme.
