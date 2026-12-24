# marketing-comms: constrained collateral generation

Given two companies and a prompt, this service produces a two-column brief in which every
field satisfies a declared layout contract: word floors and ceilings, character limits,
theme colours. The model never has the last word on whether the output fits, because that
is arithmetic.

> **Counting characters is a job for code. The model's job is content.**

This is the reference run of [galactus](../../../README.md). The reasoning is in
[docs/DESIGN.md](docs/DESIGN.md).

## Quickstart

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/). Run every command from the
repository root.

```bash
uv sync
uv run pytest runs/ai/marketing-comms/tests -q                  # no network, no API key
uv run python runs/ai/marketing-comms/evals/run.py --dry-run    # scripted adapter, no spend
```

The deterministic core (contract, validator, repair hints, fallback) runs with no
credential and no network. Only the provider-backed paths need a key.

To serve it against the real model:

```bash
export ANTHROPIC_API_KEY=...          # or put it in a git-ignored .env
uv run uvicorn api:app --app-dir runs/ai/marketing-comms/src --port 8000
```

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | none | Required only for provider-backed paths |
| `GALACTUS_MODEL` | `claude-sonnet-5` | Model id |
| `GALACTUS_MAX_REPAIRS` | 3 | Repair attempts before the deterministic fallback |
| `GALACTUS_API_KEY` | unset | Every route but `/health` requires it in `X-API-Key`; unset, those routes answer 503 |
| `GALACTUS_AUTH_DISABLED` | unset | `1` opens the routes when no key is set. Local development only |
| `GALACTUS_RATE_LIMIT_PER_MINUTE` | 10 | Limit on `POST /collateral` |
| `GALACTUS_MAX_CONCURRENT_JOBS` | 4 | Generation jobs running at once |
| `GALACTUS_MAX_PDF_PAGES` | 40 | Largest PDF accepted as context |
| `GALACTUS_RETENTION_DAYS` | 30 | How long stored context and jobs are kept |
| `GALACTUS_DB_PATH` | see `src/config.py` | SQLite file |
| `GALACTUS_LOG_LEVEL` | INFO | structlog level |

## API

Six routes. Generation is asynchronous: `POST /collateral` returns 202 with a `job_id`,
and the client polls.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Liveness; never requires a key |
| `POST` | `/companies/{company_id}/context` | Upload a context PDF (`file`, `role=sender\|receiver`), returns 201 |
| `GET` | `/companies/{company_id}/context` | List a company's uploaded context |
| `DELETE` | `/companies/{company_id}/context/{pdf_id}` | Remove one uploaded PDF |
| `POST` | `/collateral` | Request collateral, returns 202 and a `job_id`; rate limited |
| `GET` | `/jobs/{job_id}` | Poll status and retrieve the draft |

```bash
curl -F file=@meridian.pdf -F role=sender \
     localhost:8000/companies/meridian/context

curl -X POST localhost:8000/collateral -H 'content-type: application/json' -d '{
  "sender_company_id": "meridian",
  "receiver_company_id": "northwind",
  "template_id": "two_column_brief",
  "prompt": "A partnership brief emphasising supply-chain reliability."
}'

curl localhost:8000/jobs/{job_id}
```

## How it works

```
ingest ──▶ extract ──▶ ground ──▶ draft ──▶ validate ──┐
 (PDF)      (facts)    (verify)    (LLM)    (pure fn)  │
                                      ▲                │
                                      └─── repair ◀────┤ invalid, budget left
                                          (≤3×)        │
                                    fallback ◀─────────┤ invalid, budget spent
                                   (truncate)          │
                                  stored JSON ◀────────┘ valid
```

The guarantee is structural. `validate` is a pure function of a draft and a template. When
the model's draft violates the contract, the violations are computed and sent back as a
repair prompt. After three attempts the deterministic fallback truncates to fit. **The
output always satisfies the contract**: the model's cooperation makes the copy better, and
the contract does not depend on it.

Facts are grounded before drafting. A claim that cannot be resolved to a span in an
uploaded PDF is dropped. Sender and receiver context are kept separate end to end.

[docs/DESIGN.md](docs/DESIGN.md) traces one request through every step and states what is
not implemented.

## Evaluation

```bash
uv run python runs/ai/marketing-comms/evals/run.py --dry-run   # scripted adapter, no spend
uv run python runs/ai/marketing-comms/evals/run.py --json      # live, machine-readable
```

Four metrics: contract-compliance rate, repair-attempt distribution, fallback rate and
grounding precision.

## Layout

```
src/
  api.py            FastAPI surface: routes, auth, rate limit, the background job
  generate.py       Prompt and JSON Schema construction, the repair loop
  models.py         Pydantic types: PipelineState, Violation, Fact, templates
  store.py          SQLite store
  config.py         Settings read from the environment
  model/
    gateway.py      Provider port and Anthropic adapter; the only `anthropic` import
  guardrails/
    validator.py    The binding constraint. Pure function. Emits repair hints
    fallback.py     Deterministic truncation
  observability/    structlog span helpers
  layout/
    contract.py     Strict template loading; a malformed template fails at load
  ingest/
    text.py         pymupdf text path, with verifiable spans
    vision.py       Vision path, used only when the text path comes up thin
    tables.py       Table extraction
    facts.py        Fact extraction and span grounding
templates/          Layout contracts as JSON
evals/              Eval harness and cases
tests/              Test suite
docs/               Design, cloud architecture, presentation
Dockerfile          Container image for the service
```

## Docs

- [docs/DESIGN.md](docs/DESIGN.md): the reframe, the contract, one request traced end to end, and what was deliberately not built
- [docs/architecture-gcp.md](docs/architecture-gcp.md): production design target, not implemented
- [docs/architecture-aws.md](docs/architecture-aws.md): the AWS mapping and where it is not one-to-one
- [docs/deploy-cloud-run.md](docs/deploy-cloud-run.md): deploy notes for Cloud Run
- [docs/presentation.html](docs/presentation.html): ten slides, self-contained, opens offline

## Status

A prototype. It is not deployed. It has an optional API key, a per-minute rate limit on
generation and a cap on concurrent jobs; it has no cap on total model spend. The *What we
did not build* and *Standing assumptions* sections of [docs/DESIGN.md](docs/DESIGN.md)
list the deliberate omissions and the reasoning for each.
