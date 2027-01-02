# galactus

An engineering system for turning software requirements into reviewed, tested
implementations, with explicit human approval and mechanically enforced quality gates.

It lives in a repository. Open a Claude Code session here, describe a system, and galactus
interviews you for the design, draws the architecture, writes a plan you approve, builds it
with worker agents on cheaper models, and reviews the result with agents that cannot edit
it.

It is designed to build every component the design chooses (API, frontend, data, jobs,
agent, infrastructure) in Python, TypeScript or both. What has been demonstrated is
narrower: the runs listed below, and a template that renders Python, TypeScript and mixed
projects in CI. One TypeScript system has been built with it, `runs/ai/marketing-comms-ts`: offline, a mirror of the contract-bounded generator, with a scripted model and a dry-run eval only, so it shows the pipeline on a TypeScript target and says nothing about live model quality. Where the Python-shaped pipeline got in the way is in its [friction log](runs/ai/marketing-comms-ts/docs/FRICTION.md).

- **Design and decisions:** [docs/DESIGN.md](docs/DESIGN.md)
- **Architecture page:** [docs/architecture.html](docs/architecture.html) (open it in a browser)
- **Rules and routing:** [CLAUDE.md](CLAUDE.md)

## What it adds

| Without it | With it |
|---|---|
| Code arrives before anyone states the problem | A design doc and an architecture page come first, and every unbuilt box points at a queue row |
| The largest model reads files and writes boilerplate in one long context | Bounded work runs in worker agents on sonnet and haiku; the session keeps summaries |
| Rules live in a prompt and hold until they don't | Rules that matter are hooks, schema checks and a computed merge verdict |
| The agent that wrote the change judges it | Review agents are read-only, and code decides whether the change merges |
| Every new project starts from nothing | A copier template ships the same skills, hooks and specs to the new repository |

A person keeps four decisions, and nothing routes around them: the goal, the track when it
is ambiguous, approval of the plan, and the commit.

Not yet shown: that what it builds is correct by a test its builder never saw, or that it
costs less than building unaided. No build has been measured against either. That
benchmark is the first row of the build queue on the architecture page, ahead of any
further pipeline work.

## How it works

```
FRAME    /proto-scope  ──▶  /proto-design          docs/DESIGN.md, docs/architecture.html
BUILD    research ──▶ plan ──▶ refine ──▶ execute  one plan doc carries the state
                                 ▲
                                 └── you approve: READY
REVIEW   /proto-review                             findings per dimension, verdict in code
CROSS    /assumption-audit  /review-defense  /fog  attack a plan at any point
```

`/proto-build` drives the BUILD phases so you do not type each one. Most requests need
none of this: a clear bug or a one-file change is just an edit. The routing table in
[CLAUDE.md](CLAUDE.md) decides.

## What runs today, and what is simulated

The pipeline above is driven by a person in a Claude Code session. The part that runs as a
program is the design half, [src/prototyper/](src/prototyper/): a PRD goes in, and a
reviewed design and a rendered scaffold come out. This is one run of it, as the code
executes it.

```mermaid
sequenceDiagram
    autonumber
    actor P as Person
    participant C as CLI (run / resume)
    participant G as Graph (nine nodes)
    participant M as Model port
    participant D as Run directory
    participant K as checkpoints.sqlite
    participant T as copier

    P->>C: run prd.md --dry-run
    C->>G: start
    G->>D: prd.snapshot.md + sha256 (later nodes read only this copy)
    Note over G,K: one checkpoint after every node
    G->>M: route track, draft requirements
    M-->>G: SIMULATED: scripted replies, schema-checked,<br/>one repair call at most
    G->>D: spend.ledger line per charge, written before the node returns
    G->>D: requirements.md
    G->>K: checkpoint, then pause at gate 1
    C-->>P: exit 10, gate payload with decision_token
    P->>C: resume --decision (approve / revise / abort)
    G->>M: draft design, then one reviewer per dimension
    M-->>G: SIMULATED
    Note over G: verdict computed in code,<br/>two redrafts at most
    G->>D: design.md, gap-report.md
    G->>K: checkpoint, then pause at gate 2
    C-->>P: exit 10, findings, verdict, copier answers
    P->>C: resume --decision approve
    G->>T: REAL: copier renders into scaffold.tmp
    T-->>G: exit code
    G->>D: rename scaffold.tmp to scaffold (only after a good render)
    C-->>P: exit 0, summary
```

**Simulated.** Every model reply in CI and in every test. `--dry-run` uses a scripted port.
Without `--dry-run` the CLI exits 2 unless `PROTOTYPER_LIVE=1` is set; with it set and the
routed provider's key variable unset, the run ends with exit 1 before anything is sent. The
live ceiling is 1 USD (an explicit `--ceiling-usd` above it exits 2) and is checked before
each paid call.

**Routing.** A live run goes to any model priced in
[prices.json](src/prototyper/prices.json); the model's row names its provider (Anthropic,
OpenAI or Google) and the provider decides the port and the key variable. `--model M` sends
every node to one model, `--route NODE=M` sends one node elsewhere, and
`--key-env PROVIDER=VARIABLE` names a different environment variable for a provider's key
(the name, never the key). `PROTOTYPER_MODEL`, `PROTOTYPER_ROUTES` and `PROTOTYPER_KEY_ENVS`
set the same from the environment; flags win. Nothing about routing is stored with the run,
so `resume` can continue on another model or key.

**Run live, twice, on one provider.** On 2027-01-02 one small PRD was taken to the
requirements gate on OpenAI `gpt-6.2-sol`: once straight through (three paid calls, ledger
0.048464 USD) and once killed after the first paid call and resumed (three ledgered calls,
0.031617 USD). `prototyper reconcile --run-dir D --provider-usage F` compares the ledger and
trace with the provider's own usage export; it has not yet been run against that bill, so
the price table is unchecked against an invoice. The Anthropic and Google ports have never
made a call: they are tested against recorded reply shapes only, and the Google request
shape is unconfirmed until one does.

**Real.** The graph, the checkpoints, both gates, the schema checks, the deterministic
checks on each draft, the review verdict, and the copier render. The rendered scaffold is
files in the run directory. Nothing installs it, runs it, commits it or deploys it.

**On failure.**

| What happens | What the run is left with |
|---|---|
| A node raises, or the model's reply is invalid twice | Exit 1 with the error on stderr. The last checkpoint stands, and `resume` runs that node again |
| The process is killed inside a node | The same. A charge already in `spend.ledger` is counted on resume, even though no checkpoint recorded it |
| The process is killed while the scaffold is promoted | The next render first puts the previous scaffold back, or clears the leftover copy |
| The render fails or times out | Exit 3. The previous scaffold, if any, is untouched |
| A decision carries the token of a gate that is no longer pending | Exit 1 and no state change. A decision sent with no token is refused the same way, and the error names the token of the pending gate |
| A third revise at one gate, or an abort | Exit 4. The run is over |
| The PRD file is edited or deleted after intake | No effect. A changed snapshot stops the next node that reads it (the three before gate 1) |
| A run file is a symlink out of the run directory | The write is refused. This covers artifacts, trace, ledger, checkpoints and scaffold |
| The process is killed after a node wrote its file and before its checkpoint | `resume` runs the node again and replaces the file. A redraft is made from the draft the gate showed, not from the killed process's output, and that draft's `<name>.revN.md` copy is kept |
| The process is killed, or the write fails, inside a checkpoint write | The database opens and the last whole checkpoint stands. A node that had finished is either run again or its stored result is applied, never half of each; a gate decision already taken is not asked for twice |
| `trace.jsonl` ends in a torn line | The torn line is skipped when the trace is read, and the next process starts on a new line |
| Two processes are started on one run directory | The second exits 1 and changes nothing. The first holds a lock on `run.lock`, which ends with the process (POSIX only) |
| The run directory is read-only, or the disk fills | Read-only: exit 1 before anything runs. Full disk: exit 1 naming the file that could not be written, with no half-written file left; `resume` continues once there is room |

Each row has a test in
[tests/prototyper/test_fault_injection.py](tests/prototyper/test_fault_injection.py); the
kills are real `SIGKILL`s.

### Maturity

| Capability | Status |
|---|---|
| Requirements and design orchestration | Implemented, with a scripted model |
| Deterministic validation of drafts | Implemented |
| Human approval gates | Implemented |
| Review and verdict computation | Implemented |
| Scaffold rendering | Implemented; the rendered project is checked in CI per template profile, not as the output of a prototyper run |
| Live model integration | Three provider ports (Anthropic, OpenAI, Google) behind one routing table, contract-tested against recorded replies. OpenAI run live to the requirements gate, including kill and resume (2027-01-02); ledger not yet reconciled against the provider's bill. Anthropic and Google never run live; no live run past gate 1 |
| End-to-end autonomous build | Not yet demonstrated |
| Independent quality benchmark | Not yet demonstrated |

### End-to-end reference evaluation

Not yet run. It needs paid model calls, and that spend has not been approved.

When it runs, it is one PRD taken through a live run to a built system, scored by tests the
builder never saw, with the cost recorded beside a build of the same PRD made without
galactus. Until then, nothing here supports a claim about the quality or the cost of what
galactus builds. The dry-run tests show that the control flow, the gates and the failure
handling behave as described, and nothing more.

## What is in the repo

| Path | What it is |
|---|---|
| [.claude/](.claude/) | The agent: `skills/`, `agents/`, `hooks/`, `specs/` (the conventions every design is read against), and its working docs under `docs/` |
| [docs/](docs/) | The design of galactus itself |
| [src/prototyper/](src/prototyper/) | The design half as a LangGraph program: PRD in, reviewed design and rendered scaffold out. Dry-run past the requirements gate; live only up to it |
| [review/](review/) | The review engine: a standard-library CLI that validates findings and computes the merge verdict |
| [template/](template/), [copier.yaml](copier.yaml) | The project template. Manual: [TEMPLATE.md](TEMPLATE.md) |
| [ml/](template/_scaffold/{{%20py_project_root%20}}/ml/), [experiments/](template/_scaffold/{{%20py_project_root%20}}/experiments/) | The ML toolkit runs import; the run-record library. Both live inside the template scaffold and ship to generated projects; there is no root copy |
| [runs/](runs/) | Systems built with the agent |
| [evals/](evals/), [tests/](tests/) | Evals and tests for the agent itself. Two evals: [proto-research](evals/proto-research/README.md) scores the research skill's output, [prototyper](evals/prototyper/README.md) holds the gold PRDs for the LangGraph program |

How the setup was built, layer by layer: [DESIGN-PROCESS.md](DESIGN-PROCESS.md). The
pipeline's states and tools: [.claude/docs/pipeline.md](.claude/docs/pipeline.md).

## Runs

Each run is working code with its own tests and documentation.

| Run | What it is | Docs |
|---|---|---|
| `runs/ai/marketing-comms` | The reference run: length-constrained marketing copy grounded in uploaded PDFs | [README](runs/ai/marketing-comms/README.md), [design](runs/ai/marketing-comms/docs/DESIGN.md) |
| `runs/ai/marketing-comms-ts` | The TypeScript reference run: the same contract-bounded copy generator on Hono and zod, with a scripted model and a dry-run eval harness (no live eval); [friction log](runs/ai/marketing-comms-ts/docs/FRICTION.md) | [README](runs/ai/marketing-comms-ts/README.md), [design](runs/ai/marketing-comms-ts/docs/DESIGN.md) |
| `runs/ai/order-voice` | Voice ordering: retrieval and ranking over a catalogue, with an eval harness | kept local, not in this repository |
| `runs/ai/deep-research` | Offline demo of the template's deep research loop: quoted claims checked against fetched text, a code-enforced budget, scripted model, no live search | [README](runs/ai/deep-research/README.md) |
| `runs/ai/document-assistant` | Questions and simple computations over accounting documents; designed, not built | [design](runs/ai/document-assistant/docs/DESIGN.md), [page](runs/ai/document-assistant/docs/architecture.html) |
| `runs/ai/knowledge-graph` | Knowledge-graph extraction with gates and a blind judge | [README](runs/ai/knowledge-graph/README.md), [design](runs/ai/knowledge-graph/docs/DESIGN.md) |
| `runs/ml/fraud` | Tabular ML case study that ends in a refusal, not a metric | [README](runs/ml/fraud/README.md), [design](runs/ml/fraud/docs/DESIGN.md) |
| `runs/ml/lending` | Tabular ML case study | [README](runs/ml/lending/README.md), [design](runs/ml/lending/docs/DESIGN.md) |
| `runs/ml/credit` | Tabular ML prototype; the reference for the ML branch of `/new` | [README](runs/ml/credit/README.md) |
| `runs/ml/text-encoder` | Text classification: TF-IDF baseline against a fine-tuned encoder, with an int8 copy | [README](runs/ml/text-encoder/README.md), [findings](runs/ml/text-encoder/docs/FINDINGS.md) |
| `runs/ml/columnar-transforms` | Columnar layout, a tested SQL transform layer, an incremental model and an SCD2 snapshot, on DuckDB over synthetic data | [README](runs/ml/columnar-transforms/README.md) |
| `runs/ml/experiment-readout` | One experiment readout over synthetic data with known effects, exercising the template's stats-testing and causal toolkit | [README](runs/ml/experiment-readout/README.md) |
| `runs/ml/best-time-to-call-challenge` | ML coding challenge: predict the best time of day to call a customer | kept local, not in this repository |
| `runs/ml/customer segmentation` | Customer segmentation | none yet |

## Quickstart

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest -q          # the whole repo; no network, no API key
make test                 # template path and catalog checks
make test-hooks           # shell tests for the hooks under .claude/hooks
```

Research and design skills read from [Librarian](https://github.com/ramseywise/librarian)
over MCP when it is available, and say so and carry on when it is not. `.mcp.json` starts
it from `$LIBRARIAN_DIR`, or from `../librarian` (a checkout beside this one) when that is
unset. `make librarian-check` tells you which path it resolved and whether it starts.

To use the agent, open Claude Code in this directory (the hooks only fire when the session
is rooted here) and say what you want to build, or start with `/proto-scope`.

To start a new project from the template: `/new` in a session, or `make new_project`.

To re-render the architecture page after editing its spec:

```bash
uv run python .claude/skills/proto-design/assets/render_architecture.py docs/architecture.spec.json
```
