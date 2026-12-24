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
projects in CI. No TypeScript system has been built with it end to end.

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

## What is in the repo

| Path | What it is |
|---|---|
| [.claude/](.claude/) | The agent: `skills/`, `agents/`, `hooks/`, `specs/` (the conventions every design is read against), and its working docs under `docs/` |
| [docs/](docs/) | The design of galactus itself |
| [src/prototyper/](src/prototyper/) | The design half as a LangGraph program: PRD in, reviewed design and rendered scaffold out. Dry-run only so far |
| [review/](review/) | The review engine: a standard-library CLI that validates findings and computes the merge verdict |
| [template/](template/), [copier.yaml](copier.yaml) | The project template. Manual: [TEMPLATE.md](TEMPLATE.md) |
| [ml/](ml/), [experiments/](experiments/) | The ML toolkit runs import; the run-record library |
| [runs/](runs/) | Systems built with the agent |
| [evals/](evals/), [tests/](tests/) | Evals and tests for the agent itself |

How the setup was built, layer by layer: [DESIGN-PROCESS.md](DESIGN-PROCESS.md). The
pipeline's states and tools: [.claude/docs/pipeline.md](.claude/docs/pipeline.md).

## Runs

Each run is working code with its own tests and documentation.

| Run | What it is | Docs |
|---|---|---|
| `runs/ai/marketing-comms` | The reference run: length-constrained marketing copy grounded in uploaded PDFs | [README](runs/ai/marketing-comms/README.md), [design](runs/ai/marketing-comms/docs/DESIGN.md) |
| `runs/ai/order-voice` | Voice ordering: retrieval and ranking over a catalogue, with an eval harness | [design](runs/ai/order-voice/docs/DESIGN.md), [page](runs/ai/order-voice/docs/architecture.html) |
| `runs/ai/document-assistant` | Questions and simple computations over accounting documents; designed, not built | [design](runs/ai/document-assistant/docs/DESIGN.md), [page](runs/ai/document-assistant/docs/architecture.html) |
| `runs/ai/knowledge-graph` | Knowledge-graph extraction with gates and a blind judge | [README](runs/ai/knowledge-graph/README.md), [design](runs/ai/knowledge-graph/docs/DESIGN.md) |
| `runs/ml/fraud` | Tabular ML case study that ends in a refusal, not a metric | [README](runs/ml/fraud/README.md), [design](runs/ml/fraud/docs/DESIGN.md) |
| `runs/ml/lending` | Tabular ML case study | [README](runs/ml/lending/README.md), [design](runs/ml/lending/docs/DESIGN.md) |
| `runs/ml/credit` | Tabular ML prototype; the reference for the ML branch of `/new` | [README](runs/ml/credit/README.md) |
| `runs/ml/best-time-to-call-challenge` | ML coding challenge: predict the best time of day to call a customer | [README](runs/ml/best-time-to-call-challenge/README.md) |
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
