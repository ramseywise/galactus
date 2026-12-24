---
name: framework-selection
description: >
  INVOKE THIS SKILL before scaffolding a new agent (e.g. via /new-agent) or writing
  agent code from scratch, whenever the framework hasn't already been decided.
  Decides between no framework (a plain SDK tool loop), Google ADK, LangGraph, and a
  TS-native Vercel AI SDK agent based on deployment target, control-flow needs, and
  runtime (Python vs. TypeScript).
---

# Framework Selection — ADK vs LangGraph vs Vercel AI SDK

This project supports three agent frameworks. ADK and LangGraph are not layered the
way they sit relative to LangChain elsewhere — pick one per agent based on its
deployment target and control-flow needs. Vercel AI SDK is a different axis
entirely: it's the answer whenever the *runtime* is TypeScript, not Python — the
question below is deliberately asked first, since it's the one branch that isn't
about control-flow complexity at all.

---

## Decision Guide

Answer in order; stop at the first "yes":

| Question | Yes → |
|---|---|
| Does this agent need a persistent **bidirectional** audio connection — the user speaks while the agent is still speaking, and the agent must hear it? | **See "Realtime / duplex" below** — the three options there, not the three in this table |
| Is it a single loop with no pause longer than one request, and no branching the code cannot express with ordinary `if`/`for`? (You can name every step before the run starts, or there is only one step.) | **No framework — plain SDK tool loop** (or plain code plus structured calls). See `agent-architecture.md` §0, "When *not* to build a graph". Move to LangGraph only when a row below becomes true |
| Does this agent need to run in a TypeScript/Node runtime — e.g. it's the API routes of a Vercel-hosted frontend, and should deploy as part of that same build with no separate Python service? | **Vercel AI SDK** |
| Deploying on GCP / Vertex AI, want a managed session service and a maintained scaffolder CLI (`agent-starter-pack`)? | **ADK** |
| Need fine-grained custom control flow — branching, loops, parallel fan-out/fan-in, or human-in-the-loop gates at arbitrary points in the graph? | **LangGraph** |
| Already have LangChain tools, retrievers, or chains to reuse, or need multi-provider LLM support beyond Gemini? | **LangGraph** |
| Straightforward single-agent (or agent + sub-agents) assistant, Gemini-first, no exotic control flow? | **ADK** |

If none clearly apply, default to **ADK** for anything deploying to GCP, **LangGraph**
for anything that needs to run anywhere else or that already has non-Gemini LLM calls
in the codebase. A TS-native frontend that instead calls out to a separate Python
agent service (rather than hosting the agent loop itself) doesn't need Vercel AI SDK
at all — that's just an HTTP client calling whichever of ADK/LangGraph the backend
agent uses; only pick Vercel AI SDK when the agent loop itself needs to run in the
TS process.

---

## Realtime / duplex

A duplex design is one where audio flows both ways at once: the user can interrupt
mid-sentence, and the agent has to notice. It is asked first because it is the only
question here that changes the *answer set* rather than choosing within it — the three
options below are not the three above, and the request/response reasoning that follows
does not apply. The tell is that no protocol event marks the end of a turn; turn end is
inferred from the audio stream. See `agent-voice.md`, and `agent-architecture.md §6a`
for why the loop layer is a different shape.

| Condition | Pick |
|---|---|
| Deploying on GCP, Gemini-first, and the agent also needs tools and sub-agents | **ADK** — `run_live()` is the bidirectional primitive; see `cap-streaming.md` |
| Voice is the product, the transport matters more than the graph, and Gemini is not a requirement | **OpenAI Realtime** (or another voice-first realtime API) |
| The conversation is duplex but the *work behind it* needs real control flow — branching, retrieval, human-in-the-loop | **External voice framework + agent graph** — a voice runtime (LiveKit, Pipecat, a realtime API) owns the audio loop and calls a LangGraph/ADK agent per finalized turn |

The third row is the common case for anything non-trivial, and it is a two-component
design, not a framework choice: the voice runtime owns turn-taking, barge-in, and the
latency budget; the graph owns the reasoning. Keep the boundary at the finalized
transcript. Do not put a graph inside the audio loop — the graph's latency is
unbounded and the audio loop's is not.

Runtime streaming support for all four frameworks — event taxonomies, cancellation
propagation, and ADK's `run_live()` — is in `cap-streaming.md`. Read it rather than
re-deriving it here.

---

## Framework Profiles

### Google ADK

**Best for:**
- Single-agent or sub-agent-hierarchy assistants
- GCP/Vertex AI deployment (Agent Engine or Cloud Run)
- Projects that want a maintained scaffolder CLI rather than hand-rolled infra

**Not ideal when:**
- You need a graph with arbitrary branching/loops/parallel workers
- You need LLM providers other than Gemini

**References to read next:** `.claude/skills/adk-scaffold/SKILL.md`, then `.claude/skills/adk-dev-guide/SKILL.md`

### LangGraph

**Best for:**
- Agents with branching logic, loops, or reflection (retry-until-correct)
- Multi-step workflows where different paths depend on intermediate results
- Human-in-the-loop approval at specific graph nodes
- Parallel fan-out / fan-in (map-reduce patterns)
- Any LLM provider via LangChain integrations

**Not ideal when:**
- A simple single-agent assistant would do — the extra graph-authoring effort isn't worth it
- There's no need for anything beyond what ADK's built-in agent/sub-agent hierarchy gives you for free

**References to read next:** `.claude/skills/langgraph-scaffold/SKILL.md`, then `.claude/skills/langgraph-fundamentals/SKILL.md`;
also `.claude/skills/langgraph-persistence/SKILL.md` and `.claude/skills/langgraph-human-in-the-loop/SKILL.md` as needed.

### Vercel AI SDK

**Best for:**
- A TS-native assistant that lives inside a TypeScript backend/frontend project and
  deploys as part of that same build (e.g. a Vercel-hosted app's own API routes) —
  no second service, no container, no cross-language HTTP hop.
- Straightforward tool-calling loops (`streamText` + `tool()`, automatic multi-step
  tool-calling) — not a replacement for LangGraph's arbitrary graph control.

**Not ideal when:**
- The agent needs LangGraph-grade custom control flow (branching, loops,
  human-in-the-loop interrupts at arbitrary points) — build that in Python and call
  it from the TS layer instead of trying to replicate it here.
- The project's agent logic is already Python and there's no reason to also run a
  TS runtime just for this.

**Requires (scaffolded projects only):** `has_typescript: true` and
`ts_agent_framework: vercel_ai_sdk` in copier.yaml — stages a real `agent/` tree
(settings, Anthropic provider factory, tool registry, `streamText` loop,
framework-agnostic HTTP handler) at
`{{ ts_project_root }}/{{ ts_source_root }}/agent/`.

---

## Quick Reference

| | ADK | LangGraph | Vercel AI SDK |
|---|---|---|---|
| Runtime | Python | Python | TypeScript |
| Scaffolder | `agent-starter-pack` (official Google CLI) | none — hand-written via `langgraph-scaffold` | copier toggle (`ts_agent_framework`) |
| Control flow | Agent / sub-agent hierarchy, callbacks | Full graph control (nodes, edges, `Command`, `Send`) | Single tool-calling loop (`streamText`, automatic multi-step) |
| Managed deployment | Agent Engine (built-in) | Manual (Cloud Run, ECS, etc.) | Vercel (zero-config or `vercel.json`) |
| Persistence | Session service (managed or Cloud SQL) | Checkpointer (`InMemorySaver`/`SqliteSaver`/`PostgresSaver`) | None built in — add explicitly if needed |
| Multi-provider LLM | Gemini-first (Vertex AI or AI Studio) | Any provider via LangChain integrations | Any provider via AI SDK provider adapters (Anthropic by default) |
| Human-in-the-loop | Callback-based approval | `interrupt()` / `Command(resume=...)` | Not built in — use LangGraph instead if this is a hard requirement |
