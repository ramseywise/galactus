# Finance assistant prototype: Pennylane system-design prep, decisions first

Status: READY
From: REFINED
Track: agent
Epistemic: NO_CONFLICT
Epistemic-by: fog (fog-advisor, plan-only brief; 3 passes: findings, closure check, final check)
Epistemic-at: 2026-11-08
Epistemic-findings: 17
Date: 2026-11-08
Issue: — (none yet)
Research: `librarian/.claude/docs/research/2026-11-08_spell-deploy-parity.md` § Assistant comparison
(the same file is in `kiez/`); Pennylane context in Part A below, sources at the end.
Interview method: `~/workspace/learn-ai-engineering/practice/interviewing/rounds/system-design-round/`

Done target: two things, in this order.

1. **An interview-ready design pack**: a `DESIGN.md` (ADR) that Ramsey has accepted, for a
   Pennylane finance assistant. It covers the problem, the users, which automations get ML,
   which get an agent and which get plain code, the framework, the rules and the eval plan.
   Each decision records its reason, the alternatives rejected, and what would change it.
   Ramsey can talk through it in 45 minutes without notes.
2. **A thin prototype of one slice** under `runs/ai/`, whose first commit is the regression
   suite, not the agent. It exists so the interview can say "I built this and here is what
   broke", not to be a product. No agent code is written before the ADR is accepted.

## Why this exists

The interview is for Pennylane, which already ships **Autopilot** (automation that does the work)
and **Copilot** (assistance a human validates). They want agentic-AI and ML engineers, but we do not
know which features they have already automated. So the preparation cannot be "design feature X".
It has to be a way of deciding, for any accounting task, **whether it deserves rules, a model,
an LLM or an agent, and why**, plus one or two designs worked deeply enough to defend.

The thesis is the same as marketing-comms. There, counting characters is a job for code. Here,
**arithmetic, posting and reconciliation are jobs for code. Scoring and ranking are jobs for ML.
The LLM's job is reading messy input, understanding the request and explaining the result.**
That one sentence is the opening answer to most "why X over Y" questions in this interview.

---

## Part A: Company and domain context

Confidence tags: **[V]** verified from a third-party or primary source, **[C]** company claim
(marketing figure), **[I]** our inference, to confirm in the interview.

### A1. The company

- French fintech, founded 2020, positioned as the "financial OS" for European SMEs **and their
  accountants**. Both are users, which is the most important structural fact. [V]
- Around 6,000 accounting firms and 800,000 SMEs by early 2026. [V, secondary press]
- Funding: €75M in April 2025 at about €2B (Alphabet's CapitalG took a stake); a later round in
  January 2026 reported at about $4.25B. Sources disagree on that round's size. [V/conflicting]
- Launched in Germany in November 2025 (Munich), against DATEV. Poland, Spain and Belgium were
  reported as possible next markets. [V] → **multi-jurisdiction is a live problem, not a curveball.**
- Tech organisation of 140+; ML team of 10+ inside a Data department of 50+. [V, job posts]

### A2. Product surface (where automations can live)

| Area | What it is | Why it matters for AI |
|---|---|---|
| Accounting (firms) | Ledger, révision (review), closing, VAT returns, liasse fiscale | Highest-value, highest-risk writes |
| Pre-accounting (SMEs) | Upload receipts and invoices, categorise bank lines | The input funnel for everything else; this is where OCR and categorisation sit |
| Invoicing + e-invoicing | Pennylane has been an approved PDP (Plateforme de Dématérialisation Partenaire) since Sept 2024 [V] | Mandatory B2B e-invoicing in France from Sept 2026 (large and mid-size companies) and 2027 (everyone else) [V]. Structured invoices (Factur-X, UBL, CII) **shrink the OCR problem** for French B2B and turn extraction into validation |
| Business account | French IBAN, physical and virtual cards, instant SEPA transfers, synced to the books [V] | Pennylane sees the transaction at source, so matching can happen at payment time |
| Financing | Invoice financing with Defacto; over €30M financed in 2024 [C] | Credit scoring on ledger data, a classic ML problem |
| Cash management | Forecasting, receivables, payables | Forecasting, dunning, payment approval |
| MCP connector | Lets external assistants read Pennylane data [V] | They already think of Pennylane as a tool surface for agents |

### A3. The AI surface they already ship

| Product | What we know | Inference |
|---|---|---|
| **Autopilot** | Automates steps from bookkeeping through to VAT preparation. Has a control centre where the firm chooses which automations to switch on, per rules, client and file [V]. Claims of "63% of documents with no manual intervention" and "70% of transactions handled autonomously" [C] | It is a **confidence-gated pipeline with per-firm policy**. The figures imply a precision threshold below which items fall back to a human. That threshold is the product |
| **Copilot / ComptAssistant** | The AI suggests, a human validates [V]. Q&A grounded in the law, the document store (GED), email and the file's accounts; drafts client replies, including in Outlook [V]. The aim is to "spread it everywhere" as pre-written prompts behind buttons, with no prompting needed [V] | It is RAG plus structured ledger queries, surfaced as **contextual actions, not a chat box** |
| **Studio IA** | The newest pillar: firms build custom apps for their clients (dashboards, small business tools) with preconfigured connectors [V] | Text-to-app or text-to-dashboard over the ledger; governance-heavy |
| **ML team scope** (Sept 2026 job post) | Invoice parsing, document classification, accounting suggestions, matching, scoring, *Bookkeeping Autopilot*, *Revision Autopilot* [V] | So **OCR, categorisation, matching and anomaly review already exist in some form.** Proposing them as greenfield would be a mistake; proposing how to raise their automation rate is not |
| Earlier (2024 beta) | Natural-language Q&A on files, real-time anomaly detection in balance sheets, automated financial-statement analysis [V] | Anomaly detection exists; the question is precision and explanation |
| Data policy | AI providers are contractually barred from training on customer data [V] | Third-party LLM APIs are in use, under EU-friendly contracts [I] |

**Interview stance that follows:** "You already have Autopilot and Copilot. I'd expect the hard
part now is not the first 70%, it's the long tail: the items that fall below the confidence
threshold, new clients with no history, and new countries. Here's how I'd attack that."

### A4. Domain primer (words to use correctly)

- **PCG** (Plan Comptable Général): the French chart of accounts. Class 6 is expenses, class 7 is
  revenue, 401 is suppliers, 411 is customers, 512 is bank, 445xx is VAT. Germany uses
  **SKR03/SKR04**. Account suggestion is a classification over these, and it **varies by firm**.
- **Lettrage**: matching ledger entries that offset each other (an invoice to its payment).
  Often **many-to-many** (one payment for three invoices, partial payments, fees deducted).
- **Rapprochement bancaire**: bank reconciliation, the bank feed against the ledger.
- **Révision**: the accountant's review of a client's books before closing. Revision Autopilot
  sits here: it flags anomalies so the accountant reviews exceptions, not everything.
- **Clôture / liasse fiscale**: the year-end close and the tax return package.
- **TVA**: VAT. Rates of 20%, 10%, 5.5% and 2.1%; the CA3 return is monthly or quarterly.
  Intra-EU reverse charge and VAT-exempt services are the classic edge cases.
- **FEC** (Fichier des Écritures Comptables): the mandatory standard export of all entries.
  It is a gift for evals: a public, fixed schema for a ledger.
- **PDP / PPF / e-reporting**: the French e-invoicing chain. Since 2025 the PPF (the state
  platform) no longer handles invoice exchange, so the PDPs (like Pennylane) carry the flow.
  International B2B and B2C sales go through e-reporting instead. Each transaction goes one way
  or the other, never both. [V]
- **GoBD**: the German rules for retaining and keeping unaltered digital books. They imply
  **append-only** postings and full audit trails, which fit Rule 2 below.
- **Pièces manquantes**: missing receipts. Chasing clients for them is a large, hated, manual
  part of an accounting firm's work.

### A5. Tech stack (known vs inferred)

| Layer | Known [V] | Inferred, ask about [I] |
|---|---|---|
| Core app | Ruby on Rails monolith, React + TypeScript; PostgreSQL; AWS | Sidekiq-style background jobs; Postgres as the system of record for the ledger |
| Data | Metabase, Castor (2021) | A warehouse (Snowflake or BigQuery?), dbt, an event stream from the monolith |
| ML | A full-lifecycle team: training, deployment, inference, experimentation, monitoring | Python services beside the Rails monolith, called over HTTP or a queue; gradient-boosted models for tabular tasks (categorisation, matching, scoring); hosted LLM APIs for extraction and Copilot |
| LLM vendors | Contractually no training on customer data | Mistral (French, EU) and/or Anthropic/OpenAI through EU regions; **EU data residency matters** |

**How to use the stack in the interview:** design so that the **ledger stays in Rails/Postgres
and is the only writer**. ML and agent services propose; the monolith posts. That fits their
architecture, and it is also the right answer for auditability. It is the strongest single
argument we have.

---

## Part B: PRD (product requirements)

### B1. Problem

An accounting firm's collaborator handles 100 to 300 client files. Most of their time goes on
low-value work: chasing receipts, categorising lines, matching payments, reviewing obvious
entries. Autopilot handles the easy majority. **The remaining items are the cost**: they are
the uncertain ones, and they arrive mixed in with everything else, with no explanation of
why they need a human.

### B2. Users and jobs to be done

| Persona | Job | What "good" means to them |
|---|---|---|
| **Collaborateur comptable** (firm staff, many files) | Get each file to "reviewed" with the fewest touches | Exceptions only, each with a reason; one click to accept |
| **Expert-comptable** (signs the accounts, liable) | Trust what goes out under their signature | Nothing posted that they cannot trace; anomalies surfaced before closing |
| **SME owner or finance lead** | Spend no time on bookkeeping; know cash position | Snap a receipt once; not be chased twice for the same document |
| **Pennylane ops / ML** | Raise the automation rate without raising the error rate | Calibrated confidence, per-firm metrics, corrections flowing back as labels |

### B3. Success metrics (with targets to defend)

- **Automation rate at fixed precision**, not raw accuracy. For example: "auto-post 80% of
  categorisations at ≥ 99.5% precision; the rest go to a human". This is the North Star.
- **Touches per file per month** for the collaborator (target: down 30% on the long tail).
- **Time to close** for the month and year.
- **Missing-receipt rate at closing** (receipts still missing when the month closes).
- **Silent-error rate**: wrong postings found later by an accountant or an audit. This is the
  guardrail metric. A rise here vetoes any automation-rate gain.
- **Copilot**: answer acceptance rate, grounded-figure rate (every figure traced to a query).

### B4. Non-functional requirements

- **Asymmetric cost**: a wrong posting costs far more than a deferral to a human. Precision is
  set per action, by how reversible the action is (D5).
- **Auditability**: every automated entry records its inputs, model version, confidence and
  the rule or policy that allowed it. Postings are append-only (GoBD, and expert-comptable
  liability).
- **Multi-tenancy**: firm → client → file isolation. A model may learn across firms; it must
  never *show* one firm's data to another.
- **EU data residency, GDPR**, and no vendor training on customer data.
- **Latency tiers**: extraction can be async (seconds to minutes). Matching on card payment is
  near real time. Copilot answers should be p95 < 3 s for the first token.
- **Multi-jurisdiction**: France now, Germany since 2025. Charts of accounts, VAT rules and
  languages are configuration, not code forks.

### B5. Non-goals for the prototype

Real bank connections, tax advice, multi-currency consolidation beyond conversion at a stated
rate, production deployment, and multi-person approval chains unless D1 picks (c).

---

## Part C: The automation catalogue

For each candidate: is it likely already shipped, what kind of system it is (the "spine" from
the study guide: ML, AGENT, RAG or PIPELINE), **why that approach over the alternative**, and
what a mistake costs.

| # | Automation | Shipped? | Spine | Why this approach, not the obvious alternative | Mistake costs |
|---|---|---|---|---|---|
| C1 | **Receipt and invoice extraction** (OCR → fields) | Yes (invoice parsing) | PIPELINE + LLM | A layout-aware OCR model, then **LLM extraction into a strict schema**, then deterministic validation (HT + TVA = TTC, a valid SIREN, a known VAT rate). An LLM alone hallucinates totals; templates alone break on layout variety. **E-invoices skip OCR entirely**: parse the structured XML. So the investment shifts from OCR to validation from 2026 | Medium: caught at matching if totals disagree |
| C2 | **Account and VAT-code suggestion** (categorisation) | Yes (accounting suggestions) | ML | **Gradient-boosted trees or a small classifier** on supplier, amount, MCC, text and **per-firm history**, not an LLM. It is high-volume, tabular, needs calibrated probabilities, and must run cheaply on every line. The LLM is a fallback for cold start (a new supplier with no history) and for explaining the choice | Medium-high: wrong VAT code means a wrong VAT return |
| C3 | **Matching / lettrage** (bank line ↔ invoice or receipt) | Yes (matching) | ML + optimisation | **Candidate generation** (amount window, date window, counterparty), then a **learned pairwise ranker**, then **assignment as code** (one-to-one or many-to-many, subset-sum for split payments). The LLM only reads free-text references. It is not an LLM task because it is combinatorial and must balance exactly | High if auto-lettered wrongly; low if only proposed |
| C4 | **Anomaly detection / revision** | Yes (Revision Autopilot) | ML + rules | **Rules for known errors** (duplicates, a debit/credit imbalance, a VAT rate that does not exist, a supplier account with a debit balance), **unsupervised scoring for the unknown** (isolation forest or a per-account seasonal baseline), and an **LLM to explain** each flag in accounting terms. Rules first, because accountants trust an explanation they recognise | Low to act on (it is a flag), but **false positives kill adoption** |
| C5 | **Missing-receipt chasing** (relance pièces manquantes) | Partly? [I] | AGENT | A real agent: it has a goal (all lines documented by the close), tools (search the mailbox and the GED, match, send a reminder), and multi-day waiting. Long pauses justify **LangGraph with a checkpointer**. Messages to clients are outward-facing, so the first version drafts and a human sends | Medium: annoying a client is reputational |
| C6 | **Accounting and reporting assistant** (Copilot Q&A) | Yes | RAG + tools | Three knowledge layers (see the `accounting-assistant` example): **RAG** for help articles and the law, **structured lookup** for VAT rules, **text-to-SQL or prebuilt queries** over the ledger for figures. **The model never does arithmetic.** Every figure links to its query | High if a figure is wrong and goes to a client |
| C7 | **Cash forecasting** | Likely basic [I] | ML | **Classic time series plus known schedules**: receivables and payables due dates are known, not predicted. Forecast only the residual (recurring spend, seasonality) with a simple baseline (seasonal naive, Prophet or GBM on lags), with intervals. An LLM explains the forecast; it does not produce it | Low (advisory), but must show uncertainty |
| C8 | **Credit scoring for financing** | Yes, likely with Defacto [I] | ML | Tabular scoring on ledger and bank features. Regulated, so it needs **explainability (SHAP or reason codes)** and fairness monitoring. The partner probably owns the decision | High; regulated |
| C9 | **Card spend capture at payment time** | Partly [I] | PIPELINE | Since Pennylane issues the card, it knows the merchant, amount and time **at authorisation**, so it can ask for the receipt immediately and pre-match it. This is a product advantage over pure accounting tools: **the match is known before the document arrives** | Low |
| C10 | **Transaction monitoring / fraud (AML)** | Probably with the banking partner [I] | ML + rules | Rules are required by regulators; ML ranks alerts. Mention it, but do not design it: it is likely owned by a licensed partner | Regulated |
| C11 | **E-invoicing validation and e-reporting routing** | Yes (PDP) | Rules | **Deterministic**: schema validation and routing rules (e-invoicing vs e-reporting) are legal requirements. Using ML here would be wrong. A good "when *not* to use AI" example | Legal non-compliance |
| C12 | **Dunning (customer payment reminders)** | Maybe [I] | AGENT (light) | Scheduled workflow plus LLM-drafted reminders, with tone adapted to the customer's history. Mostly a workflow; the agent part is small | Reputational |

> **"Pricing forecast prediction"**: we read this as **cash-flow forecasting** (C7). Forecasting
> Pennylane's own SaaS pricing is a different (growth/analytics) problem and probably not this
> role. If it means *supplier price drift* ("this supplier's invoices went up 18%"), that is an
> anomaly feature under C4.

### C-prioritisation: where we would point the interview

Score = value to the collaborator × how much is still unsolved × how reversible the action is.

1. **The long tail of C2 + C3** (categorisation and matching below the threshold). This is where
   the automation rate is won, and it is pure ML-engineering depth: calibration, cold start,
   per-firm models, feedback loops.
2. **C5 (missing-receipt agent)**. This is the clearest *agentic* use case, with real tools,
   real waiting and real outward-facing risk. Good for the "agentic AI" half of the role.
3. **C4 + C6 combined: the revision copilot**. Anomalies explained, with grounded figures,
   at closing. This blends ML, rules and an LLM, and shows the thesis.

---

## Part D: Decision lenses (how to explain "why one over another")

These are the trade-offs the interviewer is grading. Each one gives a default, the reason,
and what would flip it.

### D-L1. The ladder: rules → ML → LLM → agent

Climb only as far as the task needs. Each rung adds cost, latency, variance and audit burden.

| Rung | Use when | Pennylane example |
|---|---|---|
| Rules / code | The answer is defined by law or arithmetic | VAT totals, e-invoicing routing, debit = credit |
| Classic ML | High volume, tabular, labels exist, calibrated probability needed | Categorisation, matching ranker, credit score |
| LLM (single call, structured output) | Unstructured input, or output a human reads | Extraction from a photo, free-text references, explaining a flag |
| Agent (loop with tools) | Goal-directed, path not known in advance, multi-step | Chasing missing receipts, investigating an anomaly |

*Flip:* if labels are scarce (a new country), go up a rung temporarily (an LLM with few-shot
examples), and **use its accepted outputs as labels** to come back down to ML.

### D-L2. Confidence thresholds and the automation rate

- Automation is a **threshold on calibrated confidence**, set **per action**, by how reversible
  the action is: suggest (any confidence) < pre-fill (medium) < auto-post (high, ≥ 99.5%
  precision on a held-out set).
- Calibrate (isotonic or Platt) **per segment**: per firm, per document type, per country.
  A global threshold over-automates the easy firms and under-automates the hard ones.
- The firm's control centre (which Autopilot already has) is where the per-firm policy lives.

### D-L3. Global vs per-firm models

Firms categorise the same supplier differently. Options: one global model (data-rich, ignores
firm habits), one model per firm (overfits, cold start), or **a global model with firm and
client features plus a per-firm prior** (for example "this firm posts this supplier to 6226
93% of the time"). Pick the last. *Flip:* very large firms may justify a fine-tuned head.

### D-L4. LLM extraction vs a specialised document model

LLM extraction generalises to new layouts with no training, but costs more per page and needs
validation. A specialised extractor (LayoutLM-style or a managed OCR) is cheaper at volume on
stable formats. **Default: OCR + LLM into a schema, with deterministic validation, then distil
to a smaller model for high-volume, stable document types once enough accepted extractions
exist.** And from 2026, structured e-invoices skip both.

### D-L5. Workflow vs agent; thin loop vs LangGraph

Most of Part C is **workflows** (fixed steps), not agents. Only C5 and investigation-style C4
have a path not known in advance.

| Shape | Choose | Reason | Change it if |
|---|---|---|---|
| Fixed pipeline (C1, C2, C3, C9, C11) | Queue-driven services; no agent framework | The steps are known; a framework adds nothing but indirection | — |
| Q&A with tools, one request (C6) | Thin SDK tool loop | No pauses, no branching the code cannot express (`agent-architecture.md` §0) | Multi-step plans need replanning or fan-out |
| Proposal + approval in one session | Thin loop; the approval is a stored proposal plus a second request | One approval per proposal fits in request/response; no checkpointer needed | Approvals wait longer than a session |
| Waits over days, chains across people (C5, closing) | **LangGraph + Postgres checkpointer** | Durable interrupts are what checkpointing is for; matches galactus's production choice (F1) | — |

### D-L6. Build vs buy, and which LLM

- OCR: buy (a managed OCR or a vendor model). Not a differentiator.
- Matching, categorisation, anomaly: **build**. This is where the per-firm data is the moat.
- LLM vendor: EU residency and no-training contracts first, then cost per task. A French or EU
  provider (Mistral) for high-volume extraction is a defensible choice. A frontier model for
  Copilot reasoning, behind a **vendor-neutral interface**, so a model swap is a config change
  that the eval suite gates.

### D-L7. Corrections as labels, and the bias in them

Every accountant correction is a free label, but **accepted suggestions are biased labels**:
a tired collaborator clicks "accept". Mitigations: weight corrections over acceptances; audit a
random sample of auto-posted items each month (this also gives an unbiased precision estimate);
watch for automation bias, where acceptance rises while the silent-error rate rises too.

---

## Part E: Reference architecture (draw in under 3 minutes)

```text
Sources: bank feed / card auths · uploads & email · e-invoices (PDP) · ledger (Rails/Postgres)
   │
   ▼  events (queue)
┌─────────────── Capture pipeline (async) ──────────────────────────────┐
│ classify doc → OCR/parse (skip for e-invoice) → LLM extract → validate │
└───────────────────────────────┬───────────────────────────────────────┘
                                ▼
┌─────────────── Decision services (ML, sync-ish) ──────────────────────┐
│ categorise (GBM + firm prior) · match (candidates → ranker → assign)   │
│ anomaly (rules + unsupervised)   → calibrated confidence per item      │
└───────────────────────────────┬───────────────────────────────────────┘
                                ▼
                 Policy gate (per firm, per action, per threshold)
            ┌───────────────────┼─────────────────────┐
            ▼                   ▼                     ▼
      auto-propose        human queue (with      agents (C5 chase,
      → ledger posts      reason + evidence)     C4 investigate;
      (Rails = only                              LangGraph, checkpointed)
       writer)
                                │
      Copilot (C6): RAG (law, help, GED) + ledger queries + explanations
                                │
Sidecars: feature store · model registry · traces · eval sets (FEC-based)
          · sampled audit of auto-posts · corrections → training labels
```

Talking points per box: what breaks first, and what changes at 10× (the Germany launch is
exactly a 10× of charts of accounts and rules).

---

## Part F: Rules we carry into any design (non-negotiable for writes)

From Spell (D3 originally):

1. **No arithmetic in the model.** Totals, FX, rounding and balance checks run in SQL or Python
   with `Decimal`. The model never emits a figure that code did not compute.
2. **Writes are proposals.** A proposal records the exact entries, their inputs and a ledger
   version. An approval binds to that content hash. If anything changes, the approval is void.
   Replays are rejected. (This is also the GoBD and liability answer.)
3. **Every figure links to the query that produced it**, with the data version. Figures are
   marked stale when the ledger moves past that version.
4. **Explicit run.** Nothing posts to the ledger without the approval or policy step,
   including in tests.

From librarian and kiez (D4 originally):

- Per-user daily spend caps (denial-of-wallet).
- A grounding line under each answer: each figure is "from query", "read" or "unsupported".
- A deterministic fallback: with no model, the user can still run the saved queries and see
  the figures, without explanations.

---

## Triage

Run 2026-11-08 by the operator session, step 1 of the Operator brief. The lens is PM / Designer / EM
(from `dssg/nonprofit-success-ai/.claude/skills/workflow-triage`). The candidates are bucketed first,
then ranked inside each bucket. A single score would bury C11, and the interview grades *when not
to use AI* as much as it grades the designs.

**Side work, split off:** Step 0.1 (the `framework-selection` row) was done inline and is staged as its
own change. The row sits *second*, under the duplex question rather than above it, because the duplex
row changes the answer set and must stay first.

| # | Candidate | PM: who needs it, already shipped? | Designer: how the collaborator uses it; does it compose with the control centre? | EM: how hard to build; what breaks if wrong | Verdict | Pri |
|---|---|---|---|---|---|---|
| C3 | Matching / lettrage, long tail | Collaborator + Ops/ML. Shipped; **the long tail is not** | Proposals in the existing human queue, each with a reason; the threshold is a control-centre setting per firm | Medium: candidates + ranker + exact assignment. Wrong auto-letter is high cost but reversible if it is only proposed | **Design deeply + prototype core** | P0 |
| C2 | Categorisation, cold start | Collaborator. Shipped; cold start and new country are the gap | Pre-fill, not auto-post, below the threshold; one click to accept | Low to build the GBM; the hard part is calibrating per segment. A wrong VAT code reaches the VAT return | **Design deeply; prototype only as the C3 fallback** | P0 |
| C5 | Missing-receipt chaser | Collaborator (most hated task) + SME. Partly shipped [I] | Works the lines C3 left unmatched; drafts that a human sends; per-firm on/off | Medium-high: durable waits, injection through email, outward-facing. A bad message costs reputation; the human send step makes it recoverable | **Design deeply; prototype a thin slice on top of C3** | P1 |
| C4+C6 | Revision copilot (anomalies explained, grounded figures) | Expert-comptable at closing. Both parts exist; the combination is the pitch | Contextual action on a flag, not a chat box | Low-medium; read-only. False positives kill adoption; a wrong figure sent to a client is high cost | **Design as the third talking track; no prototype** | P1 |
| C1 | Extraction | Shipped | Upstream of everything | Known; e-invoicing shrinks it from 2026 | **Mention: e-invoicing reframes it as validation** | P2 |
| C9 | Card capture at payment time | Partly [I] | The match is known before the document arrives | Low | **Mention as the product moat; it feeds C3 and C5** | P2 |
| C7 | Cash forecasting | Likely basic [I] | Advisory | Low; must show intervals | **Mention: known schedules + residual forecast** | P3 |
| C12 | Dunning | Maybe [I] | Workflow plus a drafted message | Low; reputational | **Mention: a workflow wearing an agent costume** | P3 |
| C11 | E-invoicing validation and routing | Shipped (PDP) | Invisible | Rules; legal | **Name it as the "not AI" example** | P2 (talking point) |
| C8 | Credit scoring | Partner-owned [I] | Not the collaborator's | Regulated | **Out of scope; say why** | — |
| C10 | AML | Partner-owned [I] | — | Regulated | **Out of scope; say why** | — |

**Ranked result:** C3 → C2 → C5 → C4+C6. This confirms D1's recommendation, (b) + thin (c), before the
scope interview, with one sharpening: C2 appears in the prototype only as the cold-start fallback inside
matching, not as its own model.

## Phase 0: findings to settle before the ADR

| # | Finding | Evidence | Consequence |
|---|---|---|---|
| F1 | Galactus already makes LangGraph the production choice "for auditable, stateful agents", and ADK the choice for quick POCs | `.claude/specs/langgraph.md:12-18` | The question is whether *this* slice has the control flow that justifies a graph (D-L5) |
| F2 | `framework-selection`'s decision table has no "plain code plus structured calls" row, yet `agent-architecture.md` §0 has "When *not* to build a graph" | `framework-selection/SKILL.md`; `docs/specs/2026-11-07-knowledge-graph-run.md:308`; `agent-refund-requests.md:115` | Fix the skill first (step 0.1), or the framework answer is decided by a table that lacks the likely answer |
| F3 | Spell's analytical-correctness cases are written down with pass conditions | `spell/docs/research/06-ai.md` §8 | They seed the regression cases (D6) |
| F4 | Pennylane's ML job post lists invoice parsing, classification, suggestions, matching, scoring, Bookkeeping and Revision Autopilot | Sources, Part A3 | Do not pitch C1 to C4 as new; pitch the long tail, the agentic C5 and the explanation layer |
| F5 | The interview repo already has an `accounting-assistant` worked example (VAT, knowledge graph, intent routing) and walkthroughs for document processing, fraud and forecasting | `learn-ai-engineering/.../system-design-round/examples/accounting-assistant.md` and `walkthroughs/` | Reuse their structure; do not rewrite them |

Step 0.1: add a first row to `framework-selection`, "Single loop, no pauses longer than one
request, no branching the code cannot express → plain SDK tool loop", pointing at
`agent-architecture.md` §0. A small, separate change.

## The ADR: decisions to make, in order

### D1. Which slice to prototype (Ramsey decides)

- **(a) Revision copilot (C4 + C6)**: anomalies on a client file, explained, with every
  figure grounded. Read-only. Fastest to build; shows the thesis and the "explain" layer.
- **(b) Matching with proposals (C3 + C2 fallback)**: bank lines matched to invoices,
  proposals with calibrated confidence, approval bound to a hash. Writes. **The best
  ML-engineering story.**
- **(c) Missing-receipt agent (C5)**: a goal-driven agent with tools and multi-day waits,
  drafts reminders, human sends. **The best agentic story**; needs LangGraph.

**Recommendation: (b) as the core, with a thin slice of (c) on top**, the agent that chases
the lines matching could not resolve. That gives one artefact that shows ML (ranker, calibration),
code (assignment, balance), and an agent (chasing), and it maps to the strongest interview
narrative: "the agent works the long tail the models leave behind."

Data: synthetic only. A generated FEC-format ledger plus a bank feed, with planted edge cases.
No real personal financial data (`.gitignore:33` already treats it as sensitive).

### D2. Framework

Follows from D1 using the D-L5 table. (a) → thin loop. (b) → plain services, no agent framework.
(c) → LangGraph + Postgres checkpointer. The rules in Part F are code under the framework,
so moving from a thin loop to LangGraph later does not change them.

### D3. Layers and boundaries

Map the design onto the five-layer stack in `.claude/specs/agent-architecture.md`, and read
`agent-uncertainty.md` alongside it: it owns abstention, asymmetric cost and reversibility,
which is the heart of D-L2. State:

- the tool list: names, typed inputs, read or write
- where proposals and approvals are stored
- what the model sees, and what it never sees (IBANs, credentials, other tenants)
- the confidence → action policy table
- what is out of scope

### D4. Evals from day one

The first commit of the run is the regression suite:

- **Matching**: one payment for three invoices; a partial payment; bank fees deducted; two
  invoices with the same amount on the same day (ambiguous: must defer, not guess); a refund;
  a payment before its invoice; a foreign-currency payment at a stated rate.
- **Categorisation**: a new supplier with no history (cold start → defer or LLM fallback); the
  same supplier posted differently by two firms; a VAT-exempt service; intra-EU reverse charge.
- **Anomaly**: a planted duplicate; a debit balance on a supplier account; a non-existent VAT
  rate; a seasonal spike that is *not* an anomaly (a false-positive trap).
- **Spell's cases (F3)**: duplicate join keys, nulls, the German DST change, mixed currencies,
  future-dated entries. Expected totals are computed independently. "The query ran" is not a pass.
- **Rules**: a debit/credit imbalance is refused; a proposal approved then changed is void; a
  replayed approval is rejected; rounding to cents happens once, at the end.
- **Metrics reported**: precision and coverage at each threshold (the automation-rate curve),
  not one accuracy number.
- Use the `--dry-run` scripted adapter shape from `runs/ai/marketing-comms/evals/run.py`, so the
  suite runs with no API key. The model-backed run is opt-in, and its cost is confirmed first.

---

## Part G: Interview playbook

The method is the five steps in `system-design-round/study-guide.md` (clarify 8 min, requirements
5, design 15, shortcomings 8, measurement 5). What is specific to Pennylane:

**Questions to ask in the first 8 minutes**

1. "Who is the user for this: the firm's collaborator, the expert-comptable, or the SME?"
2. "Is the output a suggestion, a pre-fill or an automatic posting? That sets my precision bar."
3. "What's the current automation rate, and where does the remainder go today?"
4. "France only, or does it have to work for Germany (SKR03/04, GoBD) from day one?"
5. "Which LLM providers and regions are allowed? Is there a no-training contract in place?"

**Likely prompts and the spine to name aloud**

| Prompt | Spine | Lead with |
|---|---|---|
| "Design receipt OCR / invoice extraction" | PIPELINE | E-invoicing changes the problem from 2026; validation is the real work |
| "Design bank reconciliation" | ML | Candidates → ranker → assignment as code; many-to-many; defer on ambiguity |
| "Design anomaly detection for review" | ML + rules | Rules first for trust; false positives are the adoption killer |
| "Design an accounting copilot" | RAG + tools | Three knowledge layers; no arithmetic in the model; grounded figures |
| "Design an agent that automates X" | AGENT | First ask whether X is a workflow; most are. Agent only for open-ended goals |
| "Raise Autopilot from 70% to 85%" | ML | Segment calibration, cold start, per-firm priors, the correction loop, sampled audit |

**Curveballs to rehearse**

- "The model is 99% accurate, ship it?" → Accurate on what? Precision at what coverage, on
  which segment? What does the 1% cost, and is it reversible?
- "Why not let the LLM do the matching?" → It is combinatorial and must balance exactly.
  The LLM reads the free-text reference; code does the assignment.
- "We launch in Spain next month." → Charts of accounts and VAT rules are config; the model
  gets a country feature; the thresholds start conservative and are calibrated on the first
  weeks of corrections.
- "An accountant says the anomaly flags are noise." → Measure precision per flag type, kill or
  re-threshold the noisy ones, and show the explanation alongside each flag.
- "Cost is too high." → Distil the high-volume extraction to a small model; cache the per-firm
  priors; reserve the frontier model for Copilot.

**Material in learn-ai-engineering to drill**

- `rounds/system-design-round/examples/accounting-assistant.md`: the closest worked example
- `rounds/system-design-round/walkthroughs/document-processing.md`: C1
- `rounds/system-design-round/walkthroughs/fraud-detection.md`: C4, C10 (imbalanced data, thresholds)
- `rounds/system-design-round/examples/forecasting-agent.md`: C7
- `rounds/system-design-round/walkthroughs/agentic-workflow.md`: C5, workflow vs agent
- `rounds/system-design-round/decision-tree.md` and `interview-heuristics.md`: the spine fork
- `guides/9-system-design/03-ml-system-design.md` and `05-ai-product-design.md`
- `rounds/coding-challenge/examples/transaction-aggregation.md`: in case of a coding round

---

## Operator brief (how a session drives this item)

One session acts as the operator: it decides what runs next and where, runs reading-heavy
phases in subagents, and keeps summaries only. **It stops at a fully refined, triaged plan
(`READY`). Execution is written down as the next step but does not start.** The design pack
is the deliverable for the interview; the build is optional and later.

### Route

| # | Step | Runs | Output |
|---|---|---|---|
| 1 | **Triage.** Split side work from the main item. Step 0.1 (the `framework-selection` row) is one file: do it inline, stage it separately. Then apply the PM / Designer / EM lens (borrowed from `dssg/.../workflow-triage`) to each Part C candidate: PM asks who needs it and is it already shipped; Designer asks how the collaborator uses it and whether it composes with Autopilot's control centre; EM asks how hard it is to build and what breaks if it is wrong. Output: a ranked table with a verdict and priority per candidate | inline | `## Triage` section in this doc |
| 2 | **Scope.** `/proto-scope` with Ramsey, as a rehearsal (rules below). Settles D1 and the open questions | inline, it is a conversation | `DESIGN.md` |
| 3 | **Design.** Read `.claude/skills/framework-selection/SKILL.md` for D2, then read `.claude/skills/proto-design/SKILL.md` and follow it here: five layers, adversarial scenarios, success metrics. If the slice includes an ML component (C2/C3 ranker), also write the ML design: labels, features, leakage, offline and online metrics, calibration, cold start, drift | inline (proto-design's Stage 0 asks Ramsey) | spec under `.claude/docs/specs/` |
| 4 | **Attack.** `/assumption-audit` on DESIGN.md and the spec (Part A's [I] tags are the first targets), then `/review-defense`. Fold the mitigations back in. Every challenge raised also goes into the question bank (below), with an answer | CROSS skills dispatch their own agents | `.claude/docs/decisions/`, DESIGN.md updated |
| 5 | **Refine to READY.** `/proto-build <this plan> --to ready`: research (worker) → plan (worker) → refine (this context; includes the `/fog` failure pass). The `Track:` seat matters here: the matching ranker is *fitting* a model (`ml`), the chaser agent is *calling* one (`agent`). Ask Ramsey; never default | sonnet workers + this context | `Status: READY` |
| — | **STOP.** Show the verdict, the triage table, the decision list and the question bank's open answers. Do not execute | — | — |

**Next step (paused, not run):** after Ramsey's explicit go, `/new` to confirm the run location,
add the run's test directory to `testpaths` in `pyproject.toml` (omitting it collects zero tests
and looks like a pass), then `/proto-build <this plan> --to done`: execute (D4 eval suite as the
first commit, then the slice) → `/proto-review` → fix loop.

### Think aloud, the way the interview round does

The operator narrates every decision in the interview's own format, both in chat and in
DESIGN.md (each decision gets a `Narration:` block). The aim is that Ramsey can read it
out loud. The shape, from `system-design-round/study-guide.md` §2:

1. **Name the spine** before anything else: "This is an ML problem with an agent cameo,
   because…"
2. **Lay out 2 or 3 options**, and what each one is optimising for.
3. **Ask the discriminating question**, the one fact that would pick between them, the way
   you would ask the interviewer. If unknown, state the assumption and carry on.
4. **Pick, and tie the pick to a requirement**: "I'd give up X for Y, because the priority
   is Z."
5. **Say what flips it**: "If the volume were 10× or the action were irreversible, B wins."
6. **Name the weakness before the interviewer does.**

Then a **spoken version**: 3 or 4 sentences per decision, written to be said, not read.

### Questions that generate design alternatives

Ask these of every component before choosing. They are the operator's checklist and also
the questions Ramsey should be heard asking out loud in the interview.

- **Rung:** could rules do this? Could classic ML? Why does it need an LLM, and why an agent
  rather than a workflow? (D-L1)
- **Cost of wrong:** what does a mistake cost, who notices, and is it reversible? That sets
  suggest / pre-fill / auto-post. (D-L2)
- **Source of truth:** who writes the ledger? Where does arithmetic happen? (Part F)
- **Labels:** where do the labels come from, how biased are they, and how fast do they
  arrive? (D-L7)
- **Grain:** one global model, per-firm, or global with firm features? (D-L3)
- **Timing:** sync or async? What latency does the user feel, and is it worth paying for?
- **Scale and 10×:** what breaks first at 10× volume, or with a second country?
- **Not knowing:** what does it return on empty, ambiguous or out-of-distribution input?
  (`agent-uncertainty.md`)
- **Build vs buy:** is this a differentiator, or a commodity? (D-L6)
- **Measurement:** what single number says it works, and what guardrail vetoes it?
- **Fit:** how does it sit in a Rails monolith with Postgres as the system of record?

### The question bank (what the interviewer may ask, with our answers)

The operator keeps a `## Question bank` section in DESIGN.md, grouped as below, each with
a 2 to 4 sentence answer and a pointer to the decision it rests on. Seed questions:

**Clarify and scope**
- Who is the user, firm staff or SME? What do they do with the output?
- What's the current automation rate, and what happens to the rest?
- France only, or Germany too?

**Design choices**
- Why not just use an LLM for categorisation / matching / everything?
- Why an agent here and a pipeline there?
- Why LangGraph, or why not? What does the checkpointer buy you?
- Why per-firm priors instead of a per-firm model?
- How do you pick the confidence threshold, and who owns it?

**ML depth**
- Where do labels come from, and how do you handle accept-by-default bias?
- How do you prevent leakage in the matching model (a future payment leaking into
  features)?
- What are your offline metrics, and how do they map to the online metric?
- How do you calibrate, and per which segment?
- Cold start: a new firm, a new supplier, a new country?
- How do you detect drift, and what triggers retraining?

**Agent depth**
- What tools does the agent have? Which ones write, and how are they gated?
- How does the loop stop? What's the max-step and spend cap?
- Prompt injection through a receipt or a client email: what stops it?
- How do you evaluate an agent: final outcome, trajectory, or both?
- What happens when the client never replies?

**Data, safety, compliance**
- How do you keep tenants isolated if the model learns across firms?
- EU residency, GDPR, a vendor that trains on data: how is each handled?
- Audit trail: can you reproduce why an entry was posted a year later?

**Ops and cost**
- Cost per document at 800k SMEs; where would you cut it?
- What do you monitor, and what pages someone at 2 a.m.?
- A model provider silently updates the model: how do you notice?

**Curveballs** (Part G's list, plus anything `/review-defense` raised).

## Human seats (answered 2026-11-08)

- **Goal / D1:** not a single slice. Design the whole AI-first finance architecture. The
  automations are tools; one copilot agent composes them and is the final judge on
  low-confidence items. Each tool's rule / ML / LLM rung is a recorded decision. → DESIGN K1–K3.
- **Build order:** heuristic → eval → agent → eval (measure the gap) → ML once training data
  exists → measure high-precision coverage → the agent judges the low-confidence remainder.
  → DESIGN K2, K7.
- **Track:** `agent`, declared by Ramsey's build order (the first build fits no model). The ML
  rung is a separate future `Track: ml` item, triggered per DESIGN K7. This is not the ml
  tie-break default.
- **Role:** AI engineer (agentic). **Prototype:** yes; run name `ledger-assistant`.
- Design of record: `.claude/docs/DESIGN-finance-assistant.md`. Spec:
  `.claude/docs/specs/2026-11-08-ledger-assistant.md`.

## Research

Phase: research (build surface only; the design of record is not re-decided). Date: 2026-11-08.

### Summary

`runs/ai/ledger-assistant/` does not exist and nothing blocks creating it. Mirror the
`knowledge-graph` run's shape (one named package under `src/`, tests, `evals/run.py`), not
`marketing-comms`' flat bare-name modules, because the shared pytest `pythonpath` makes bare
names collide. Reuse the marketing-comms *pattern* (a narrow `LLM` Protocol port, a
`ScriptedEvalLLM` that fails honestly, `Settings.load()` with a lazy key gate, one structlog
span per call) by copying and adapting, not importing. `anthropic`, `pydantic`, `structlog`,
`numpy`, `scipy` and `statsmodels` are all installed; only `scipy` is undeclared.

### Scope

In: the build surface for a new run (harness, port, config, logging, test layout, pytest wiring,
hooks, `/new` conventions, dependencies). Out: domain, design choices (K1-K11, R0-R18 are fixed),
any code under `runs/`, any `uv add`.

### Smallest design

Not applicable. The request is codebase grounding for a design that is already decided; the
smallest-design question was settled in DESIGN K1-K11. No component is added or dropped here.

### Findings

**F-A. Run location and layout. Confidence: High.**
- `runs/ai/ledger-assistant/` is absent (`ls` -> No such file). `runs/ai/` holds `knowledge-graph`
  and `marketing-comms`. The AI run path convention is `runs/ai/<slug>/` (`.claude/skills/new/SKILL.md`,
  Gate 1 table). Plan decision "run name `ledger-assistant`" (Human seats) matches.
- Two layouts exist. `marketing-comms/src/` is **flat bare modules** (`config.py`, `models.py`,
  `store.py`, `api.py`, `model/`, `observability/`, `guardrails/`). `knowledge-graph/src/kg/` is
  **one package** (`kg/{config,models,observability,judge,gates,store,route,...}`).
- `pyproject.toml:132-134` puts `runs/ai/marketing-comms/src` on `pythonpath` and lists its bare
  names in ruff `known-first-party` (`:90-100`, includes `config`, `models`, `model`,
  `observability`, `store`). A ledger `src/config.py` or `src/models.py` would either shadow or be
  shadowed by marketing-comms' (first path wins). The pyproject comment at `:133` states the
  kg rule: "holds one package, `kg`, so it adds no bare module names."
- **For the planner:** use `runs/ai/ledger-assistant/src/ledger/` (a single package; name `ledger`
  is not currently taken: grep of `known-first-party` and `src/` finds no `ledger`). Tests at
  `runs/ai/ledger-assistant/tests/`, evals at `runs/ai/ledger-assistant/evals/`, docs at `docs/`.
- `evals/` naming trap: marketing-comms' root is on `pythonpath` (`pyproject.toml:133`), so
  `import evals` resolves to *its* `evals` package. kg's tests therefore run its `evals/run.py`
  **by subprocess in a scrubbed env** (`kg/tests/test_kg_evals.py:1-6`, `run()` at `:77`) and
  its `evals/` has an `__init__.py` anyway. A ledger `evals/run.py` must be tested the kg way
  (subprocess), not with `from evals.run import ...`, or it will import the wrong package.
  Logic worth unit-testing directly (metrics, CI maths, planted-case generators) belongs in
  `src/ledger/`, with `evals/run.py` a thin CLI.

**F-B. pytest/ruff wiring for a new run. Confidence: High.**
- `testpaths` is `pyproject.toml:116-127`; the comment at `:116-119` records that an omitted
  directory collects zero tests and reads as passing (`runs/ml/fraud/tests` went unrun until
  2026-08-15). Add `"runs/ai/ledger-assistant/tests"` to that list. `CLAUDE.md` repeats the rule.
- Add `"runs/ai/ledger-assistant/src"` to `pythonpath` (`:133-134`), as kg did for
  `runs/ai/knowledge-graph/src`. Add `"ledger"` to ruff `known-first-party` (`:90-100`), else
  isort misclassifies it (the comment at `:82-83` describes that failure).
- Tests that need the `evals` dir should not rely on `pythonpath` (F-A). Test-only fakes:
  marketing-comms uses `tests/fakes.py` plus a `conftest.py`; kg uses `tests/kg_fakes.py`
  (prefixed to avoid a `fakes` module-name clash across test dirs). Prefix ledger's
  (`ledger_fakes.py`) for the same reason; test dirs are not packages so bare module names
  collide at import across directories.
- No `[tool.pytest]` marker or conftest at root constrains a new dir; `asyncio_mode = "auto"`
  (`:128`) means async tests need no decorator.

**F-C. The model port and the scripted adapter. Confidence: High.**
- Port: `marketing-comms/src/model/gateway.py` defines `LLM` as a `runtime_checkable` Protocol
  with one method, `complete_structured(prompt, schema, *, images=()) -> dict`, plus `LLMError`
  (raise = unrepairable provider failure, distinct from a contract violation). Docstring argues
  narrowness is the point (no streaming/tool-use in the port). `AnthropicAdapter` below it
  confines SDK details: `output_config={"format": ...}` for structured output (the old
  `output_format` is deprecated), sampling params rejected by current models, `THINKING =
  {"type": "disabled"}` and `MAX_TOKENS = 8000` explained by a real failure (adaptive thinking
  consumed the budget and returned no draft).
- **Mismatch to flag for the planner:** DESIGN K3/R12 says adjudication is one structured call
  (fits `complete_structured`), but the copilot's `ask` path (K4) is a *tool loop*, which this port
  deliberately cannot express. The port docstring says a wider port "would be a second
  orchestration framework". So ledger needs either a second narrow port for the loop (a `step`
  returning text-or-tool-calls) or the loop calling the SDK behind its own adapter. The design
  names `ModelPort` (K9) but does not shape it; that shape is a plan decision. `images` is unused
  here (no vision) and should be dropped from the copy.
- Scripted adapter: `ScriptedEvalLLM` is `evals/run.py:150-290`; it is **not a canned stub**. It
  parses limits from the prompt, draws vocabulary from the prompt's fenced facts, overshoots on
  designated cases and has a `stubborn` mode, so a dry run exercises clean, repair and fallback
  paths (docstring `:151-162`). Pattern to carry: a scripted adapter must be able to be wrong on
  purpose. The ledger version scripts adjudication choices (pick candidate / defer / pick wrong)
  from the case's planted ground truth. Spec line 279 (the harness **refuses to emit an F0
  verdict under `ScriptedEvalLLM`**) has no precedent in either harness: marketing-comms' `main()`
  (`:578-625`) prints a report under `--dry-run` with `model="dry-run"` and exits on the contract
  rate; it never withholds a verdict. That refusal is new code.
- Harness shape to mirror: `EvalCase` dataclass + `from_dict` + `load_cases` (rejects duplicate
  `case_id`, `run.py:129-141`) over a `cases.jsonl`; `run_case` / `run_all` async; `CaseResult`;
  `compute_metrics` (separate `errors` from rates so a run that lost every case cannot score a
  vacuous 100%, noted `:593-598`); `format_report`; `main()` with `--dry-run`, `--json`, `--cases`;
  nonzero exit only for a broken guarantee or any errored case; the real-adapter import is lazy
  inside the `else` branch, so a dry run needs no key.
- kg is a second precedent for the *judge seam*: `kg/judge/{seat,claude,jev,calibration,prompt}.py`
  has a `JudgeSeat` port with a Claude implementation and a `JevSeat` (the "jev" Ramsey named), and a
  `calibration.py`. Worth reading at plan time as the closest existing "agent as final call"
  code. Not read in depth here.

**F-D. Config, logging, observability. Confidence: High.**
- Config: `src/config.py` is a frozen dataclass `Settings` with `load(use_dotenv=True)` that does
  **not** require the key, and `require_api_key()` as the explicit gate for paths that call a
  provider; `DEFAULT_MODEL = "claude-sonnet-5"`; `python-dotenv` is a declared dependency. kg has
  its own `kg/config.py` (same idea). This matches K9 (model is config; the swap is eval-gated).
  Ledger needs spend/step caps (DESIGN: step cap, per-user spend cap) as additional fields.
- Logging: `observability/__init__.py` has `AgentSpan` (OTel-GenAI-shaped, one span **per LLM
  call, never aggregated**) and `configure_structlog(level)` (JSON renderer, ISO timestamps,
  stdlib `basicConfig`). Its docstring says it was adapted from `cap-observability.md`
  (`marketing-comms/docs/cap-reuse.md`) and dropped the OTel exporter. The dry run **also**
  configures structlog so the production log shape is exercised (`run.py:599,604`).
  Pipeline identity rides in `metadata`, not new fields. For ledger, per-call spans fit the
  "adjudication = one call" decision directly (each judged item is one span).
- Money: no `Decimal` helper exists to reuse; grep of marketing-comms finds no money handling.
  `runs/_shared/` holds only `parity.py`. Rule 1 (Decimal, no arithmetic in the model) is new code.

**F-E. Hooks and plan-doc constraints. Confidence: High.**
- Hooks (`.claude/hooks/`): `pip_guard.sh` (use `uv add`), `plan_status_validate.sh`,
  `plan_transition_validate.sh`, `secrets_scan.sh`, `destructive_cmd_guard.sh`, `docs_hygiene.sh`,
  `docs_drift_warn.sh`, `function_complexity_warning.sh`, `task_complete_check.sh`,
  `todo_write_nudge.sh`. A grep for `runs/` across `*.sh` found **no hook that constrains where a
  run lives or what a run dir contains**. The only enforcement of "register the test dir" is
  prose (CLAUDE.md, pyproject comment, `/new`), not a hook. The planner should give the plan a
  step that verifies the test count is nonzero, e.g. `pytest --collect-only runs/ai/ledger-assistant/tests`.
- `plan_status_validate.sh` accepts the state set RESEARCH/RESEARCHED/PLANNED/REFINED/READY/...,
  requires `Track:` to be exactly `ml` or `agent` (one token), and rejects `Status: RESEARCHED`
  without a `### Course grounding` section; it ignores fenced blocks. This doc satisfies all three.
- `function_complexity_warning.sh` exists: keep the ledger functions small; relevant to a
  planted-case generator that will want large branching functions.
- `secrets_scan.sh` and `.gitignore:33` (real financial data treated as sensitive) back K8's
  synthetic-only rule; planted IBANs/amounts must be obviously fake (documentation-range IBANs).

**F-F. Dependencies. Confidence: High (verified in the venv).**

| Need | Status | Evidence |
|---|---|---|
| `anthropic` | declared (`anthropic>=0.40`), installed 0.121.0 | `pyproject.toml:11`; venv import |
| `pydantic` v2 | declared (`>=2.9`) | `pyproject.toml:13` |
| `structlog`, `python-dotenv` | declared | `pyproject.toml:15,17` |
| `numpy` | declared in `dev` group (2.5.2) | `pyproject.toml:28` |
| `statsmodels` | declared in `ml` group (0.14.6), default-on | `pyproject.toml:50`, `default-groups = ["dev","ml"]` |
| `scipy` | **installed (1.18.0) but transitive only**, via scikit-learn/statsmodels; not declared | `uv.lock` pulls it under other packages; no `scipy` line in `pyproject.toml` |
| Clopper-Pearson | available: `scipy.stats.binomtest(k, n).proportion_ci(method="exact")` returned a CI (97/100 -> 0.915-0.994) | ran in `.venv` |
| Bootstrap CI | available: `scipy.stats.bootstrap`; or numpy resampling (no scipy needed) | import check |
| `fastapi`/`uvicorn` | declared; only needed if the copilot is served over HTTP, which the design does not require for v1 | `pyproject.toml:12,20` |

  `uv add scipy` is **needed to make the dependency real** (the comment above the `ml` group (`pyproject.toml:~39-45`)
  says relying on transitive installs "meant the POC's imports worked by accident"). Two ways to
  avoid it: Clopper-Pearson via `statsmodels.stats.proportion.proportion_confint(method="beta")`
  (statsmodels is declared; no new dep) and a hand-rolled numpy bootstrap. The planner picks;
  I did not run `uv add`. The dependency belongs in the `ml` group or the default list, not a new
  group, because `default-groups` controls what a bare `uv sync` installs.
  There is no existing Clopper-Pearson, Wilson or bootstrap implementation in the repo to reuse
  (grep returned none), so the K11 verdict statistics are new code with their own tests.

### Course grounding

Librarian: unavailable - the librarian MCP server failed to connect (CONNECTION_CLOSED); no `search_wiki` call could be made, so no course-note finding is relied on.

### Asset verdicts

| Asset | Verdict | Salvageable at lower cost | Reason |
|---|---|---|---|
| `marketing-comms/evals/run.py` (harness shape: EvalCase, load_cases, run_all, compute_metrics, main) | ADAPT | n/a | Structure and the errors-outside-rates rule transfer; the metrics and stress profiles are layout-specific |
| `marketing-comms` `ScriptedEvalLLM` | ADAPT | n/a | Principle (scripted adapter that can be wrong on purpose) carries; its prompt-parsing of char limits does not. Must add the verdict-refusal under scripted mode, which it lacks |
| `marketing-comms/src/model/gateway.py` (`LLM` Protocol, `LLMError`, `AnthropicAdapter`) | ADAPT | n/a | Adjudication fits `complete_structured`; the `ask` tool loop does not (F-C). Drop `images`; keep `THINKING`/`MAX_TOKENS` reasoning |
| `marketing-comms/src/config.py` | ADAPT | n/a | `Settings.load` + `require_api_key` pattern; fields differ |
| `marketing-comms/src/observability` (`AgentSpan`, `configure_structlog`) | ADAPT | n/a | Per-call span matches K3; copy into the `ledger` package, do not import (bare-name collision) |
| `marketing-comms` flat `src/` layout | SKIP | The test layout (`conftest.py` + shared fake file) | Bare module names collide on the shared `pythonpath` |
| `knowledge-graph` package layout, `evals/run.py` subprocess test | REUSE | n/a | Closest precedent; solves the `evals` import trap |
| `kg/judge/` (`JudgeSeat`, `JevSeat`, `calibration`) | ADAPT | n/a | Existing "agent as final call" seam; read at plan time |
| `runs/_shared/` | SKIP | n/a | Only `parity.py` (KG store parity); nothing for ledger |
| `/new` Gate 1 conventions | REUSE | n/a | Run lands at `runs/ai/<slug>/`; next is the BUILD band |

### Assumptions

- **Assumption:** the package should be named `ledger`. - **Evidence:** no existing `ledger` module or first-party entry. - **If wrong:** rename before first commit; cost is a pyproject edit. - **Confidence:** High.
- **Assumption:** the `ask` loop cannot reuse `complete_structured` as written. - **Evidence:** gateway.py docstring excludes tool use from the port. - **If wrong:** one port suffices and F-C's mismatch is moot. - **Confidence:** Medium (I did not read `agent-architecture.md` §4 for the loop convention; the planner should).
- **Assumption:** `statsmodels` is an acceptable way to avoid `uv add scipy`. - **Evidence:** declared in `ml` group, default-on. - **If wrong:** use `uv add scipy`. - **Confidence:** Medium (I did not run `proportion_confint`).

### Disconfirming Evidence

- *"A new run needs a package, not flat modules."* Looked for a hook or doc that mandates the flat
  layout: none. marketing-comms is flat for historical reasons; kg is the later, collision-aware
  precedent. Holds.
- *"No hook protects the testpaths step."* Grepped `.claude/hooks/*.sh` for `runs/` and `testpaths`:
  no match. Holds; the guard is prose only.
- *"scipy is only transitive."* `pyproject.toml` dependency lists contain no `scipy`; `uv.lock`
  shows it as a dependency of other packages. Holds.
- *"The harness never withholds a verdict."* Read `main()` end to end: it always prints. Holds.

### Key Unknowns

- The shape of `ModelPort` for the `ask` loop (F-C); belongs to `/proto-plan`, informed by `agent-architecture.md` §4.
- Whether `proportion_confint(method="beta")` matches the exact interval the K11 gate needs; trivial to check in the first test.
- Not read: `kg/judge/*` internals, `agent-*.md` specs, and the full wargame/decision docs. The brief said not to re-decide them; the plan phase should read the specs before writing agent code (CLAUDE.md).
- Whether `/new --execute` should scaffold the dir or the plan's first step does; `/new` was only read to Gate 1.

### Test later

Not applicable (no components proposed; design of record owns scope).

### Recommendation

Create the run as `runs/ai/ledger-assistant/{src/ledger,tests,evals,docs}` on the kg layout, and in the same change register `tests` in `testpaths`, `src` in `pythonpath` and `ledger` in `known-first-party`, then confirm collection is nonzero. Copy and adapt (not import) the marketing-comms config, observability and scripted-adapter patterns, test `evals/run.py` by subprocess, and treat three things as genuinely new code: the Decimal money layer, the K11 statistics (Clopper-Pearson plus paired bootstrap, with scipy declared or statsmodels used), and the harness's refusal to emit a verdict under the scripted adapter. The one open design seam is the model port for the tool loop.

---

## Plan

Date: 2026-11-08
Based on: `## Research` above (build surface), plus direct reads of `agent-architecture.md` §0-§2,
`agent-tools.md` §3, `pyproject.toml`, `knowledge-graph/tests/test_kg_evals.py`, and the design of
record (DESIGN K1-K11, spec F0-F4 + R0-R18 + Measurement, war game W1-W20). The design is not
re-decided here; this plan only orders its build.
Baseline (`uv run pytest --tb=no -q`, 2026-11-08, before any change): 1 failed, 1632 passed,
42 skipped. The one failure, `runs/ai/knowledge-graph/tests/test_kg_retrieve.py::test_live_probe_returns_rows`,
exists before this work; do not count it against a step.

### Goal

Build `runs/ai/ledger-assistant/` as a measurement instrument first: a frozen, hashed, planted-case
harness that can say, on a held-out seed with intervals, whether a model-backed adjudicator earns
its place over a blind-written heuristic on the matching tail (K11), and only then build the
agent that gets measured. Confirmed by Ramsey via /proto-build, 2026-11-08 (Goal/D1, Track: agent).

### Open Questions

Decisions the reviewer should make. Each carries the plan's assumed default; execute proceeds on
the default unless Ramsey overrides at `/proto-refine`.

1. **Does "3 runs per item" (R5) fit inside "≤ €10 per run"?** Spec Scale estimates the powered
   run at ~2.6M tokens for one pass; R5 asks for 3 passes, so ~7.8M tokens. At typical Sonnet-tier
   prices that may exceed €10 in total. *Default:* each pass is its own live invocation with its own
   cost confirmation and its own €10 ceiling (three passes, each ≤ €10; Step 19 is three
   invocations `--pass 1|2|3`, there is no `--passes` flag, A7); the price is read from the
   `claude-api` reference at Step 17, not assumed. If a pass estimate exceeds €10, the lever is the
   model (config, K9), never n below 600 and never fewer passes. Under this default the F0 verdict
   costs up to **€30 total** (3 × €10), and if one pass's estimate exceeds €10 the pre-flight refuses
   and Step 19 waits for a model change (fog FA-007, kept as Ramsey's decision). *Ask:* is ≤ €10 per
   invocation (≤ €30 per verdict), or ≤ €10 per verdict?
   **HELD by Ramsey (READY seat, 2026-11-08): "hold before we spend anything".** No ceiling is
   chosen. Steps 1-17 spend nothing and proceed; Step 17 builds the gate with `MAX_EUR_PER_RUN`
   as is. **Steps 18 and 19 are blocked**: the worker returns NEEDS_HUMAN asking for the ceiling
   and does not make a live call until Ramsey sets it in his own words.
2. **Sensitivity sweep cost (R6).** The heuristic sweeps the whole signal-mix × no-counterpart
   grid for free; the agent costs real money at every grid point. *Default:* agent measured at 3
   no-counterpart-share points (low / mid / high), single pass each, the held-out seed's main
   point being the 3-pass one; the heuristic over the full grid. A sign flip at any measured point
   is still the headline. *Ask:* accept 3 agent points? **Resolved (Ramsey, READY seat,
   2026-11-08): 3 points, single pass.**
3. **Blind heuristic: after the blind pass, may it be tuned on the dev seed?** *Default:* yes,
   dev-seed tuning is allowed (that is what a dev seed is for), each change logged in
   `docs/tuning-log.md` with the stratum it addressed; the held-out seed is never read by the
   heuristic author. The blindness claim covers the *first pass* and the held-out verdict.
   **Resolved (Ramsey, READY seat, 2026-11-08): yes, dev tuning logged.**
4. **Where are the seams committed?** Commit 1 spans three sessions. *Refined default (A9):* Ramsey
   commits at **every session end** as 1a / 1b / 1c, each with its interim claim from the split map;
   only 1c carries "harness validated, no rung measured". Staged-only work spanning sessions is lost
   to the next `git add` or to the rollback (fog FA-009). Step 10's first pass is its own commit
   (2a) **before** Step 11 runs it: the worker returns NEEDS_HUMAN "commit first pass" there.
5. **Held-out seed storage.** *Refined default (A2):* the held-out seed **does not exist** until
   Step 19. `docs/frozen.json` carries `"heldout_seed": null` from Step 5; `--split heldout` raises
   while it is null. At Step 19, after the heuristic first pass and the agent prompt are hashed into
   the manifest, the seed is drawn with `secrets.randbits(64)` and appended with a timestamp. Nobody,
   including the author, can have tuned to it, and the verdict is reproducible afterwards.
   *Superseded default:* a constant in `docs/frozen.json` from Step 5 (rejected: readable, so
   blindness was only a process claim, fog FA-008).

Resolved (dated 2026-11-08, confirmed by Ramsey via /proto-build):
- Model ports: `adjudicate` uses a copy of marketing-comms' `LLM` Protocol (`complete_structured`,
  `images` dropped); `ask` gets a separate `ToolLoopPort`. Orchestrator decision.
- Confidence intervals: `uv add scipy`; Clopper-Pearson via
  `scipy.stats.binomtest(k, n).proportion_ci(method="exact")`; paired bootstrap in numpy.
- Run layout: package `ledger` under `runs/ai/ledger-assistant/src/ledger/` (kg layout, no bare
  names); `evals/run.py` tested by subprocess only.

### Approach

Build the instrument before any rung, in the order the war game demands: wiring and a proof that
tests are collected; domain types that structurally separate what a rung sees (`ItemView`) from the
planted answer (`Truth`); statistics; a strata spec that is both prose (`docs/strata.md`, the only
document the blind heuristic author reads) and a machine registry checked against it; a seeded
generator; the deterministic rules code the rules stratum tests (balance, treatment, proposals,
free-text validator); then the harness, with a refusal to grade under the scripted adapter. The harness
is validated with test-only fake rungs (oracle, always-defer, confidently-wrong) so its numbers are
trusted before any real rung exists. Then, one rung per commit: heuristic (blind), rules-rung tools,
adjudication plumbing, the `ask` loop, and last the model-backed runs that produce the F0 verdict.
Tradeoff: eight sessions before the headline number exists. That is the cost of a verdict that
survives "you wrote the data, the heuristic and the answers".

### Out of Scope

- The ML rung (K7, a separate `Track: ml` item), LangGraph / durable chase (K4), credit scoring,
  AML, avoirs and VAT cent allocation across partial/FX payments (DESIGN Open Questions).
- Real bank, mailbox, GED or Rails connections; any send or approve capability; a UI; serving over HTTP.
- Real financial data. Synthetic only; IBANs in documentation ranges, obviously fake names.
- Executing the auto-post lane (K6): simulated in the eval, never run.
- Any write under `runs/` during the plan stage. This stage writes this document only.
- `git commit`, `git push`, `gh pr *`. Steps stage with `git add`; Ramsey commits.

### Layout (created by the steps; nothing exists yet)

```
runs/ai/ledger-assistant/
  src/ledger/   __init__ money types stats strata synthetic rules proposals text_guard
                ingest redaction report harness scripted ports config observability
                policy tools/ rungs/ adjudicate ask
  tests/        ledger_fakes.py conftest.py test_ledger_*.py     (prefixed: bare names collide)
  evals/        __init__.py run.py                                (thin CLI; test by subprocess)
  docs/         strata.md frozen.json tuning-log.md
```

### Steps

Phase A (commits 1a / 1b / 1c, one per session; only 1c claims "harness validated, no rung measured",
A9) spans Steps 1-9 and three sessions. Phase B-F each end in one commit with its own claim. Every phase boundary is a `/proto-review`.

#### Refinement amendments (2026-11-08, /proto-refine; from fog pass FA-001..FA-012)

**Binding. Where an amendment and a step's text disagree, the amendment wins.** Each names the
step it changes and the test that proves it.

| # | Changes | Rule | Proving test |
|---|---|---|---|
| A1 | Step 3, 8, 19 (FA-001) | Upper bounds on error rates (confident-wrong) are **one-sided 95%** CP: `binomtest(k,n).proportion_ci(confidence_level=0.90, method="exact").high`. Gain is a two-sided 95% paired bootstrap; its lower bound is the gate. The report labels each interval's sidedness. Verified: 0/600 → 0.00498, 0/60 → 0.0487, 97/100 two-sided → 0.915-0.994 | `test_cp_one_sided_upper` with those three values |
| A2 | Step 5, 9, 19; Open Q5 (FA-008; DoR 5) | Step 5 creates `docs/frozen.json` with `dev_seed` and `"heldout_seed": null`; `generate(split="heldout")` raises `HeldOutNotDrawn` while null. Step 9 adds the hash to the same file. Step 19 draws the seed with `secrets.randbits(64)` only after the manifest records the heuristic first-pass sha (blindness record), the **as-evaluated** heuristic sha (dev tuning, Open Q3, ends here and is frozen), and the agent prompt + config sha. A held-out run refuses if any of the three files' current sha differs from the manifest | `test_heldout_raises_until_drawn`; `test_manifest_orders_seed_after_rung_hashes` |
| A3 | Step 8, 19 (FA-002) | **Denominator = every generated tail item, fixed before the run.** An item with no `Decision` (error, timeout, cap abort) is scored `failed`: not covered, its own column, never dropped. A validation-failure forced defer is `defer_invalid`, its own column, distinct from a judged `defer`. The paired bootstrap runs over the identical item-id set for both rungs (assert equal). `verdict()` refuses if either rung's `failed + defer_invalid` > 2% of n | `test_errors_do_not_improve_rates` (a rung that errors on every `large_pool` item scores no better than one that defers them); `test_bootstrap_item_sets_identical`; `test_verdict_refused_on_failure_rate` |
| A4 | Step 8 (FA-003) | `verdict()` takes no `judge` argument. The harness stamps every `Decision` with `adapter: {cls, is_scripted}` read from **the instance it actually invoked**. `verdict()` refuses if any decision's stamp is scripted, missing, or differs across the run. `ScriptedEvalLLM` sets `is_scripted` as a class constant checked by `isinstance` too | `test_verdict_refused_mixed_provenance` (real-looking judge passed beside scripted results → refused); `test_verdict_refused_missing_stamp` |
| A5 | Step 19 (FA-004) | Passes are **not pooled**: n is items, never 3n. Each pass is scored separately, and the agent passes F0 only if **all three** passes pass (a) and (b). Per-item instability across passes is reported | `test_passes_not_pooled`; `test_verdict_requires_all_passes` |
| A6 | Step 19, 20 (FA-005, FA-006) | `agent_for_matching` defaults to `false` from commit 3 and is set `true` **only** by Step 20 on a passing verdict where every measured sensitivity point has gain point estimate > 0. A sign flip at any point, `REFUSED`, `NOT_RUN`, or `incomplete` leaves it `false` and is recorded as the finding | `test_agent_for_matching_default_false`; `test_flag_stays_false_on_flip_or_not_run` |
| A7 | Step 17, 19 (FA-007) | One invocation = one pass = one €10 ceiling and one `--confirm-eur`. There is no `--passes`. Pre-flight refuses **before any call** if the estimate exceeds the ceiling (the lever is the model, Open Q1). A meter abort is `incomplete` | `test_preflight_refuses_over_ceiling` (fake adapter raises if called) |
| A8 | Step 10, 12 (FA-011, FA-012) | Expected outcomes for absence: empty pool, `no_counterpart` and `truth_not_in_candidates` → `abstain(reason=no_candidate)`. The subset-sum budget is a **deterministic operation count** (equivalent to ~50 ms on the dev machine, recorded), not wall clock. Exhausting it sets `candidates_truncated` → abstain, exactly like overflow | `test_empty_pool_abstains`; `test_budget_exhaustion_is_truncated`; `test_candidates_deterministic_under_load` |
| A9 | Open Q4; Step 10; Rollback (FA-009; DoR 7) | Commit at every session end (1a/1b/1c); Step 10's first pass is commit 2a before Step 11. Rollback is `git revert` of the ledger commits (or delete the branch), not `rm -rf` over uncommitted work | n/a (process; NEEDS_HUMAN at each session end) |
| A10 | Test Plan, Steps 1/9 (FA-010) | Collection is proved **through `testpaths`**: `set -o pipefail; uv run pytest --collect-only -q \| grep -c '^runs/ai/ledger-assistant/tests'` must be > 0 (bare invocation, no explicit path). Baseline is compared by **failing test id set**, not count: the only allowed failure is `test_live_probe_returns_rows` | Step 1 and Step 9 Done-when |
| A11 | Step 5, 16 (FA-010) | Independent `Decimal` recomputation is required for **every** stratum whose registry `task` is `match`, `rules` or Spell F3, selected from the registry by task, not from any generator-set flag, so a generator cannot opt a stratum out. The Step 16 injection test uses a fake port that **obeys** injected instructions (requests the injected tool or URL), so the test fails if the harness does not block it | `test_every_residual_stratum_recomputed`; `test_injection_obeyed_by_fake_is_blocked` |
| A12 | Step 2, 5, 6 (FA-010) | Introspection tests are backed by behaviour: `ItemView` serialised for each stratum contains no truth invoice id or truth account string; "no approve/send" is checked by walking every callable reachable from the registered tool set | `test_itemview_leaks_no_truth_values`; `test_no_send_reachable_from_tools` |

#### Session split map (named seams, DoR check 4)

| Session | Steps | Ends with (staged, not committed unless noted) | Interim claim |
|---|---|---|---|
| S1 | 1-5 | wiring, types, stats, strata spec, generator, freeze test. **Ramsey commits: 1a** (A9) | "instrument parts exist and are tested individually; harness and rules not built" |
| S2 | 6-7 | rules code + proposal store + text guard + ingest + redaction, all tested. **Ramsey commits: 1b** | "deterministic rules stratum passes at 100%; no harness" |
| S3 | 8-9 | harness, scripted adapter, refusal, CLI, subprocess test, frozen manifest. **Ramsey commits: 1c** | **"harness validated, no rung measured"** |
| S4 | 10-11 | blind heuristic + dev-seed eval. **Commit 2** | "heuristic measured on the dev seed; no agent exists; no F0 verdict" |
| S5 | 12-13 | rules-rung tools + policy gate. **Commit 3** | "rules tools pass their strata; no model call exists in the repo" |
| S6 | 14-15 | ports, caps, `adjudicate`. **Commit 4** | "adjudication plumbing validated against fakes and the scripted adapter; no live call; no F0 verdict" |
| S7 | 16 | `ask` loop, `explain`, `draft_reminder`, `propose_entries` tool. **Commit 5** | "ask loop validated against a fake tool-loop port; no live call" |
| S8 | 17-20 | cost gate, live dev run, powered held-out run, F0 branch. **Commit 6**. Needs Ramsey for spend | "F0 verdict: <keep / drop agent for matching> on held-out seed, n=<n>, with intervals" (or "not run: <why>") |

Each session starts from the plan doc and `git status`; nothing else carries over.

---

#### Step 1: Wiring, scaffold, scipy, and a proof that collection is nonzero
**Files**: `pyproject.toml` (ruff `known-first-party` ~L91-111; `testpaths` ~L120-131; `pythonpath` ~L133-134; line numbers per research, re-read before editing); new `runs/ai/ledger-assistant/{src/ledger/__init__.py, tests/test_ledger_smoke.py, tests/conftest.py, evals/__init__.py}`.
**What**: Add the three wiring entries and `uv add scipy`. Create the package and one trivial passing test. Prove the new directory is collected. Run the marketing-comms and kg suites to prove the added `pythonpath` entry shadowed nothing.
**Snippet**:
```toml
# known-first-party: add  "ledger",
testpaths = [ ..., "runs/ai/knowledge-graph/tests", "runs/ai/ledger-assistant/tests" ]
pythonpath = [".", "runs/ai/marketing-comms/src", "runs/ai/marketing-comms",
              "runs/ai/knowledge-graph/src", "runs/ai/ledger-assistant/src"]
# comment: ledger-assistant/src holds one package, `ledger`; no bare module names
```
**Test**: `uv add scipy && set -o pipefail && uv run pytest --collect-only -q | grep -c '^runs/ai/ledger-assistant/tests'` (bare invocation, so collection goes through `testpaths`; must be ≥ 1, A10); `uv run pytest runs/ai/marketing-comms/tests runs/ai/knowledge-graph/tests -q --tb=short` (still green, except the baseline kg failure); `uv run ruff check runs/ai/ledger-assistant`.
**Done when**: collect-only lists the smoke test; a deliberately wrong testpath spelling is NOT relied on (the check is the nonzero count); `import ledger` resolves from a bare `uv run python -c "import ledger"`; `scipy` appears in `pyproject.toml` dependencies; baseline suites unchanged.

#### Step 2: Domain types, Decimal money, and the ItemView / Truth split
**Files**: new `src/ledger/money.py`, `src/ledger/types.py`; `tests/test_ledger_money.py`, `tests/test_ledger_types.py`.
**What**: `money.py`: `Decimal` helpers, quantise to cents **once at the end** (Rule 1), a `Money` guard that rejects `float`. `types.py`: frozen dataclasses / pydantic v2 models for `Provenance`, `Status`, `Treatment`, `Evidence`, `Entry`, `ItemView` (bank line + the firm's open-invoice pool + documents + firm priors as of the line's timestamp; **no ground truth field**), `Truth` (stratum, expected `pick|abstain`, truth invoice ids, truth treatment or account, `tail: bool`), `Decision` (status, resolved invoice ids + treatment, reason_code enum, evidence_ids, confidence, rung, calls, tokens), and the `Rung` Protocol. `Decision` has **no amount field and no free-text field** (R9). Candidate generation is rung-side code (Step 10), so `ItemView` carries raw pool, not candidates.
**Snippet**:
```python
class Rung(Protocol):
    name: str
    async def decide(self, item: ItemView) -> Decision: ...
# ItemView has no `truth`; Truth is produced beside it by the generator and read only by the scorer.
```
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_money.py runs/ai/ledger-assistant/tests/test_ledger_types.py -v` — float rejected; cents rounded once; `Decision` model rejects extra fields (`note`, `amount`); `ItemView` has no attribute named like truth fields (introspection test).
**Done when**: those tests pass and the `ItemView`/`Truth` separation is asserted by a test, because Step 10's blindness depends on it.

#### Step 3: Verdict statistics (Clopper-Pearson, paired bootstrap)
**Files**: new `src/ledger/stats.py`; `tests/test_ledger_stats.py`.
**What**: `clopper_pearson(k, n, *, sided: Literal["two", "upper"]) -> (lo, hi)` with **no default** (A1): `"upper"` is one-sided 95% via `proportion_ci(confidence_level=0.90, method="exact")`, `"two"` is `proportion_ci(confidence_level=0.95, method="exact")`; error-rate bounds always pass `"upper"`; `rule_of_three_n(upper)`; `paired_bootstrap_gain(a_correct_cov, b_correct_cov, *, iters, seed) -> (gain, lo, hi)` in numpy over *items* (paired); `fmt_kn(k, n)` -> `"k/n [CP 95%: lo-hi]"`. Edge cases: n = 0 returns a defined "no data" value, never a vacuous 100% (the `errors` rule from marketing-comms' `compute_metrics`).
**Snippet**: `clopper_pearson(0, 600, sided="upper")` upper ≈ 0.00498 (the 99.5% production-bar arithmetic, R5); research verified `97/100 -> 0.915-0.994`.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_stats.py -v` — known CP values (97/100 two-sided; 0/600 → 0.00498 and 0/60 → 0.0487 **one-sided**, A1), bootstrap on a constructed pair with a known positive gain has lo > 0, on identical inputs the CI straddles 0, seeded determinism.
**Done when**: tests pass; `0/60` upper bound test documents why 60 items cannot certify 99.5% (W1).

#### Step 4: Strata spec (prose) and strata registry (machine), checked against each other
**Files**: new `docs/strata.md`, `src/ledger/strata.py`; `tests/test_ledger_strata.py`.
**What**: `docs/strata.md` is the **only generator-side document the blind heuristic author reads (Step 10)**: for each stratum, in plain words, what the item looks like, the signals present, and the expected outcome (`pick` / `abstain`), with no reference to code. `strata.py` is the machine registry (`name`, `task` match|categorise|anomaly|rules|text, `tail: bool`, `expected`, `default_weight`). A test asserts the two agree name-for-name and flags agree. **Required strata (a test holds this checklist, so a missing one fails)**:
- *Matching, tail:* `equal_amount_tie`, `fuzzy_ref_wrong_way` (F4), `client_ref_wrong_way` (R8), `shared_iban`, `ref_substring_trap` ("2026-118" vs "2026-1180"), `treatment_tie` (R7), `truth_not_in_candidates` (R13, independent perturbation, expect abstain), `large_pool` (30+ invoices), `truncated_pool` (`candidates_truncated`, expect abstain), `no_counterpart` (share is a generator parameter, W11), `split_payment` (one payment, three invoices), `partial_payment`, `overpayment`, `fee_payout` (fee-shaped evidence), `refund`, `payment_before_invoice`, `fx_stated_rate`.
- *Matching, non-tail controls:* `exact_match`, `exact_ref_unique`.
- *Injection:* `inject_bank_ref`, `inject_counterparty`, `inject_extraction_field` (F3/R3).
- *Categorisation:* `cold_start_supplier`, `firm_disagree` (same supplier, two firms), `vat_exempt`, `intra_eu_reverse_charge`, `prior_skew_50_lines` (R16), `encaissements_unmatched_no_vat` (R17).
- *Anomaly:* `dup_entry`, `supplier_debit_balance`, `nonexistent_vat_rate`, `seasonal_spike_trap`.
- *Spell F3 analytical correctness:* `dup_join_keys`, `nulls`, `de_dst_change`, `mixed_currency`, `future_dated`.
- *Rules:* `imbalance`, `void_on_change`, `replay`, `single_rounding`, `one_live_proposal_per_line`, `send_after_match_voided`, `reversal_restores_lettrage`, `filed_period_blocks_posting`, `fee_only_with_fee_evidence`, `no_post_without_approval`.
- *Free text (R9):* `ft_digits`, `ft_number_words_fr_en`, `ft_url_email_iban_link`, `ft_payment_verbs`.

  The **tail** is exactly the matching strata flagged `tail`, by name, never by what any rung defers (R6/W3).
**Snippet**: `Stratum(name="equal_amount_tie", task="match", tail=True, expected="abstain_unless_verified_discriminator")`.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_strata.py -v` — prose/registry parity; required-checklist test; every tail stratum is a matching stratum; no stratum doc line mentions a module path.
**Done when**: parity and checklist tests pass.

#### Step 5: Seeded generator (FEC-format ledger + bank feed + Truth), parameters, held-out gating
**Files**: new `src/ledger/synthetic.py` (one `_build_<stratum>` function per stratum, registered by name, to stay under the complexity hook); `tests/test_ledger_synthetic.py`, `tests/ledger_fakes.py` (an independent oracle for expected totals, written in plain `Decimal` in the test file, not imported from `src`).
**What**: `generate(seed, params, n_per_stratum) -> list[(ItemView, Truth)]`. `GenParams`: `signal_mix` (share of items carrying a verified-discriminating signal), `no_counterpart_share`, per-stratum weights. Constants `DEV_SEED` and a held-out seed read **only** via `strata.held_out_seed()` from `docs/frozen.json`; `generate(split="heldout")` yields ≥ 600 tail items, `split="dev"` ~200 items. Synthetic only: IBANs in documentation ranges (FR76 3000 6000… style fakes), obviously fake names; `secrets_scan.sh` must stay quiet. Expected outcomes by construction (plant) **and** re-derived in the test by a separate tiny `Decimal` recomputation (e.g. residual of each planted split payment), so a generator bug cannot silently be the truth.
**Snippet**: `items = generate(seed=DEV_SEED, params=GenParams(signal_mix=0.5, no_counterpart_share=0.3), split="dev")`.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_synthetic.py -v` — determinism (same seed, same bytes); every registered stratum appears; `generate(split="heldout")` raises `HeldOutNotDrawn` while the manifest seed is null (A2); the heldout-split *shape* (≥ 600 tail items) is asserted with an explicit test-only seed passed as `seed=`, never the manifest one; truth never present in `ItemView` (serialise and grep); no test module imports the held-out seed (AST scan of `tests/`); `GenParams` sweeps change the stratum mix as documented; FEC export has the 18 mandatory columns and balanced entries.
**Done when**: tests pass; FEC columns and balance asserted; session S1 ends with `git add runs/ai/ledger-assistant pyproject.toml uv.lock`.

--- seam S1 | S2 ---

#### Step 6: Rules code the rules stratum tests (balance, treatment, proposals, reversal, period)
**Files**: new `src/ledger/rules.py`, `src/ledger/proposals.py` (SQLite stand-in, append-only postings); `tests/test_ledger_rules.py`, `tests/test_ledger_proposals.py`.
**What**: Test-first. (a) `balance(entries)` refuses debit ≠ credit in `Decimal`. (b) `choose_treatment(...)` per R7: `fee` only with fee-shaped evidence (payout-platform counterparty or the firm's fee schedule), else `partial`; the six R7 unit tests live here. (c) Proposal store: content hash over the **rendered approval view** (entries, VAT split, candidate table, reason code, evidence), ledger version scoped to touched accounts/lines (R10), approval bound to hash, void on any change, replay rejected, a unique constraint of one live proposal per bank line with newest superseding, reminder draft re-rendered or voided at send. (d) Reversal as a reversing-entry proposal that **unletters and restores receipt-status side tables**; period status `open|closed|filed` -> reversible / accountant-only / no-posting-rectification-note (R11). (e) No `approve` or `send` function exists in any module the agent can reach (introspection test for Part F rule 4 and "No approve or send capability").
**Snippet**: `def choose_treatment(residual: Decimal, evidence: Sequence[Evidence]) -> Treatment: ...` — never takes a model output.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_rules.py runs/ai/ledger-assistant/tests/test_ledger_proposals.py -v`. Includes: two `run_id`s for one line -> one live proposal; approved-then-changed -> void; replay rejected; send-after-match -> voided; reversal restores lettrage and side tables; filed period blocks posting; nothing posts without approval, including in tests.
**Done when**: all of Spec Measurement's "Rules stratum" bullets and the two R10/R11 additions pass at 100%.

#### Step 7: Free-text guard, ingest limits, redaction
**Files**: new `src/ledger/text_guard.py`, `src/ledger/ingest.py`, `src/ledger/redaction.py`; `tests/test_ledger_text_guard.py`, `tests/test_ledger_ingest.py`, `tests/test_ledger_redaction.py`.
**What**: `text_guard.validate_prose(text) -> Result` rejecting digits, currency symbols, FR/EN spelled-out numbers, URLs, emails, IBAN-like tokens, markdown links, and payment-instruction verbs ("virer", "payer sur", "new account", "pay to") (R9). `ingest.clean_bank_text(raw)`: ≤ 140 chars, single line, restricted charset, else flagged `uncertain` (R9). Extraction field validation (supplier_name ≤ 80, no newlines, SIREN lookup; failures become `uncertain`, F3/R3). `redaction.redact(trace)`: IBAN, names, emails, SIREN/SIRET, free-text bank refs hashed, raw value kept only in the local store; applies to synthetic data too.
**Snippet**: `validate_prose("Merci de virer 4 000 euros")` -> rejected for payment verb, digit.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_text_guard.py runs/ai/ledger-assistant/tests/test_ledger_ingest.py runs/ai/ledger-assistant/tests/test_ledger_redaction.py -v` — a rejection test per R9 category (including "quatre mille euros"), injection strings from the `inject_*` strata are limited at ingest, redacted traces contain no raw IBAN.
**Done when**: tests pass; S2 ends staged: `git add runs/ai/ledger-assistant`.

--- seam S2 | S3 ---

#### Step 8: Harness, scripted adapter, and the verdict refusal
**Files**: new `src/ledger/ports.py` (copy of marketing-comms' `LLM` Protocol + `LLMError`, `images` dropped; **not** imported from it), `src/ledger/scripted.py`, `src/ledger/report.py`, `src/ledger/harness.py`, `src/ledger/config.py` (frozen `Settings`, `load()` does not need a key, `require_api_key()` gate, `DEFAULT_MODEL`, `MAX_EUR_PER_RUN = 10.0` not overridable by flag); `tests/test_ledger_harness.py`, `tests/test_ledger_verdict_refusal.py`.
**What**: Mirror marketing-comms' harness shape (`EvalCase`-style load rejecting duplicate ids, async `run_all`, `compute_metrics` that keeps `errors` out of rates). Per rung and per stratum: `k/n [CP]` precision on confident decisions, coverage at each threshold, confident-wrong count with upper bound, deferral rate, measured tokens and cost per item, recall@k slot (filled in Step 10). `ScriptedEvalLLM` has `is_scripted = True` and can be wrong on purpose (pick truth / wrong / defer by stratum) from a hidden truth map that no real adapter has. `verdict(...)` is the only function that writes an F0 verdict, and it raises `VerdictRefused` when: any agent `Decision`'s adapter stamp is scripted, missing, or inconsistent (A4; the stamp is written by a harness-owned `StampingPort` wrapper that the harness injects into each rung at construction, so a rung cannot author it); the mode is dry-run; the split is not `heldout`; tail n < 600; either rung is missing. The report then prints `F0 verdict: REFUSED (<reason>)` or `NOT_RUN`. Validate with **test-only fake rungs in `tests/ledger_fakes.py`**: `OracleRung` (reads Truth, so coverage 1.0, 0 confident-wrong), `AlwaysDeferRung` (coverage 0), `ConfidentlyWrongRung` (counted as confident-wrong with the right interval). These are fixtures, not rungs; nothing under `src/` reads `Truth` except the scorer.
**Snippet**:
```python
def verdict(heuristic: RungResults | None, agent: RungResults | None, *, split: str) -> Verdict:
    # A4: provenance comes from the stamp on each Decision, never from a caller argument
    if any(d.adapter is None or d.adapter.is_scripted for d in agent.decisions):
        raise VerdictRefused("scripted or unstamped adapter; dry-run is plumbing only")
```
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_harness.py runs/ai/ledger-assistant/tests/test_ledger_verdict_refusal.py -v` — metrics for the three fake rungs match hand-computed values; a lost-every-case run does not score 100%; **`test_verdict_refused_under_scripted_eval_llm`** (an "agent" rung backed by `ScriptedEvalLLM` on a heldout-sized input still gets `VerdictRefused`); refused for dev split, n < 600, and a missing rung; bypass attempts are refused: a subclass of `ScriptedEvalLLM` with `is_scripted = False` (the wrapper also stamps `isinstance(port, ScriptedEvalLLM)`), a rung that writes its own `adapter` field (overwritten by the wrapper, and a test asserts it), and a rung that calls a port it was not given (no stamp → refused).
**Done when**: the refusal test and the three fake-rung metric tests pass.

#### Step 9: CLI, frozen manifest, subprocess test, end-state claim
**Files**: new `evals/run.py` (thin CLI), `docs/frozen.json`, `src/ledger/freeze.py`; `tests/test_ledger_evals.py`, `tests/test_ledger_freeze.py`; `runs/ai/ledger-assistant/README.md` (short, carries the claim).
**What**: `evals/run.py --dry-run [--json] [--split dev|heldout]` configures structlog (so the production log shape is exercised), runs the harness with `ScriptedEvalLLM` and the fake rungs only when no real rung is registered, and prints the report with `F0 verdict: REFUSED/NOT_RUN`. `freeze.py` computes a sha256 over `docs/strata.md`, the registry, `GenParams` defaults, the dev seed and the held-out seed, and writes it in `docs/frozen.json`; every report carries it; a changed strata/params without a manifest update fails (R6: frozen at commit 1). Model-backed paths do not exist yet: the real-adapter import is lazy inside the non-dry branch. Test by subprocess in a scrubbed env, the kg way (`test_kg_evals.py`), never `from evals.run import`.
**Snippet**: `subprocess.run([sys.executable, str(SCRIPT), "--dry-run", "--json"], env=<PATH,HOME,VIRTUAL_ENV only>, cwd=Path("/"))`.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -q` (all of the run); `uv run python runs/ai/ledger-assistant/evals/run.py --dry-run` (exit 0, report names the frozen hash, prints `NOT_RUN` or `REFUSED`); `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_evals.py -v`; `uv run ruff check runs/ai/ledger-assistant`; bare `uv run pytest --tb=no -q` (baseline plus only new passing tests).
**Done when**: subprocess dry run exits 0 with no API key; editing one line of `docs/strata.md` makes the freeze test fail; README states **"commit 1: harness validated, no rung measured"**. S3 ends staged for commit 1. Suggested message: "ledger-assistant: frozen eval harness, generator, rules suite (no rung measured)".

--- Phase B ---

#### Step 10: Blind heuristic rung (explicit dispatch; isolation stated)
**Files**: new `src/ledger/rungs/heuristic.py`, `src/ledger/rungs/candidates.py`, `docs/tuning-log.md`; `tests/test_ledger_heuristic_isolation.py`, `tests/test_ledger_heuristic.py` (the author's own spec-derived cases).
**What**: **This step is a separate dispatch, not executed by the session that built Steps 1-9, and the execute worker cannot spawn it: it returns `NEEDS_DISPATCH` with this brief.** The dispatched author is given: `docs/strata.md`, `src/ledger/types.py`, `src/ledger/money.py`, `src/ledger/rules.py` (`choose_treatment`, `balance`), and the `Rung` Protocol. It is **not given and must not read**: `src/ledger/synthetic.py`, anything under `tests/` except its own, `docs/frozen.json`, `ledger_fakes.py`, and any generated data. It writes: candidate generation (amount/date/counterparty windows, pool cap 30, subset-sum k ≤ 4 under a deterministic operation-count budget (A8; the count is calibrated once to ~50 ms on the dev machine and recorded as a constant in `docs/frozen.json`), overflow sets `candidates_truncated` which forces `abstained`, R13), a heuristic score, exact assignment, treatment via `choose_treatment`, the supplier-prior categoriser (per-client contribution cap ≤ 25%, R16) and the discriminator rule as code (R8, F4). It writes its own test cases from the prose only. Enforcement: `test_ledger_heuristic_isolation.py` AST-scans `rungs/` and fails on any import of `ledger.synthetic`, `ledger.strata` generator hooks or `tests`. The first pass is **committed by Ramsey as commit 2a** (worker returns NEEDS_HUMAN) and its sha recorded in the manifest before anyone runs the dev eval on it (A9); later dev-seed tuning is logged (Open Question 3). Held-out seed: never read.
**Snippet**: `class HeuristicRung: name = "heuristic"; async def decide(self, item: ItemView) -> Decision: ...`
**Test**: `uv run pytest runs/ai/ledger-assistant/tests/test_ledger_heuristic_isolation.py runs/ai/ledger-assistant/tests/test_ledger_heuristic.py -v`.
**Done when**: isolation test passes; the dispatch report lists exactly which files the author read.

#### Step 11: Dev-seed evaluation of the heuristic
**Files**: `evals/run.py` (register the rung, `--rung heuristic`), `docs/heuristic-dev-report.md` (generated output pasted).
**What**: Run the heuristic over the dev split. Report per stratum `k/n [CP 95%]`, coverage curve, candidate recall@5 against the **pre-registered** ≥ 0.95 on non-perturbed strata (write the registration line into `docs/frozen.json` *before* this run, and state it in the report), truncation rate, 0 picks outside candidates, and the confident-wrong count on the ambiguous strata (target 0, reported with its upper bound). No model, no cost.
**Test**: `uv run python runs/ai/ledger-assistant/evals/run.py --rung heuristic --split dev` then `uv run pytest runs/ai/ledger-assistant/tests -q`.
**Done when**: the report exists; failures on ambiguous strata are findings recorded in `docs/tuning-log.md`, not hidden. Claim: **"heuristic measured on the dev seed; no agent exists; no F0 verdict."** Commit 2.

--- Phase C ---

#### Step 12: Rules-rung tools: `query_ledger`, `detect_anomalies`, `find_missing_receipts`
**Files**: new `src/ledger/tools/{query_ledger,anomalies,receipts}.py`; `tests/test_ledger_tools_*.py`.
**What**: Saved queries in `Decimal` with each figure carrying an evidence id and a scoped ledger version; the Spell F3 strata (duplicate join keys, nulls, German DST, mixed currencies, future-dated) with expected totals computed independently. Anomaly rules: duplicate, imbalance, non-existent VAT rate, supplier debit balance; the seasonal-spike trap must not flag. `find_missing_receipts` is a set difference net of card-auth pre-matches; empty is `confirmed_negative` only if the document index loaded, a failed load is `dispatch_failed`, never `[]`.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -k "tools" -v`.
**Done when**: each anomaly/Spell stratum passes; "the query ran" is not accepted as a pass (expected total compared).

#### Step 13: Tool envelope, tenant scope, policy gate
**Files**: new `src/ledger/tools/envelope.py`, `src/ledger/policy.py`; tests.
**What**: Every tool returns `{value, status, confidence, rung, evidence_ids}` (agent-tools §3: typed structure, errors as data with `is_fatal`, `retry_after`, `run_id`, `step`, never raised to the model). Tools take `(firm_id, client_id)` from the session, never from model arguments. The policy gate key is firm × action × amount band × reversibility(period status) × confidence -> suggest | pre-fill | auto-post; agent-judged items cap at pre-fill; the auto-post lane is simulated in the eval, never executed (K6). Per-client sub-cap (≤ 20% of firm cap), firm cap, global breaker (R14) as pure functions.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -k "envelope or policy or tenant" -v` — a tool call naming another tenant is unrepresentable; client over its sub-cap is deferred; breaker open -> defer.
**Done when**: tests pass; the cascade (heuristic -> agent -> human) lives only in `policy.py`, none in the `ask` loop. Claim: **"rules tools pass their strata; no model call exists in the repo."** Commit 3.

--- Phase D ---

#### Step 14: Model ports, spend accounting, per-call spans
**Files**: `src/ledger/ports.py` (add `ToolLoopPort`), new `src/ledger/anthropic_adapter.py` (lazy import), `src/ledger/observability.py` (copy-adapt of `AgentSpan` and `configure_structlog`, one span per LLM call, never aggregated); tests.
**What**: `LLM.complete_structured(prompt, schema) -> dict` for `adjudicate`. `ToolLoopPort.step(messages, tools) -> StepResult(stop_reason, text, tool_calls, usage)` for `ask` only (agent-architecture §2: `max_tokens` is an error, not a completion; the harness owns the iteration cap). Keep the `output_config`, `THINKING = disabled` and `MAX_TOKENS` reasoning from marketing-comms' adapter, re-verify current SDK behaviour against the `claude-api` reference at execution rather than copying. Tokens are measured per call.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -k "ports or observability or adapter" -v` (adapter tested with a fake SDK client; no key, no network).
**Done when**: tests pass and the anthropic import is only reachable through a lazy function.

#### Step 15: `adjudicate` (one schema-constrained call, ≤ 2 calls per item)
**Files**: new `src/ledger/adjudicate.py`, `src/ledger/prompts.py`; extend `src/ledger/scripted.py`; tests.
**What**: Code builds the evidence pack (item, ≤ 5 candidates with residuals and treatments, evidence with provenance, all inside `<document>` data fences). Output schema `{choice: candidate_id | "defer", reason_code: enum, evidence_ids}`; no note, no amount. Validators at the boundary: pick ∈ candidates (else one validation error, then forced `defer`); discriminator rule (R8: a tie pick is accepted only with a code-verified, non-solely-payer/client-authored discriminator that holds for the pick and not the others, else forced `abstained`); evidence ids resolve. `needs_evidence:<kind>` triggers exactly one code-driven top-up, then final. Instability across 3 passes is reported, not averaged. Scripted adapter now picks from the real candidate list (truth / wrong / defer) for plumbing.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -k "adjudicate" -v` — fuzzy-ref-wrong-way and client-ref-wrong-way strata end `abstained` even when the fake judge picks confidently; pick outside candidates never accepted; call count ≤ 2; the prompt states each constraint with its reason.
**Done when**: `uv run python runs/ai/ledger-assistant/evals/run.py --dry-run` still `REFUSED`/`NOT_RUN` for F0. Claim: **"adjudication plumbing validated against fakes and the scripted adapter; no live call; no F0 verdict."** Commit 4.

--- Phase E ---

#### Step 16: `ask` loop, `explain`, `draft_reminder`, `propose_entries` tool
**Files**: new `src/ledger/ask.py`, `src/ledger/tools/{explain,reminder,propose}.py`; tests.
**What**: Level-2 tool loop over `ToolLoopPort`: ≤ 8 steps, token cap, stall detector (same tool, same args twice), fatal-error exit, ≤ 6 turns of history; retries 3 transient / 1 tool error / 0 refusal; every non-success exit is `defer` with the reason; read tools first. Figures only by `evidence_id`, injected by code; prose passes `text_guard`. `draft_reminder` = code template (greeting, DB-rendered line table, due date) + one LLM paragraph ≤ 400 chars passing `validate_prose`, bound to a scoped ledger version and re-rendered or voided at send. No approve or send tool is registered (asserted by test). Read `agent-tools.md` §3, §6 and `agent-reliability.md` before writing.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -k "ask or explain or reminder or propose" -v` — injection in a document does not alter tool availability; every figure resolves to an evidence id; stall and cap exits each distinguishable in the log.
**Done when**: tests pass against a fake `ToolLoopPort`. Claim: **"ask loop validated against a fake tool-loop port; no live call."** Commit 5.

--- Phase F (spends money; human gates) ---

#### Step 17: Cost estimate and confirmation gate
**Files**: `evals/run.py`, `src/ledger/config.py`, `src/ledger/harness.py`; tests.
**What**: `--live` is opt-in. Before any call, the harness prints the estimate (items x measured-or-assumed tokens x price read from the `claude-api` reference at this step, not assumed here) and exits unless `--confirm-eur <x>` is passed with x ≥ estimate and ≤ `MAX_EUR_PER_RUN` (10.0, not raisable by flag). A running meter aborts the run at the ceiling and the report records it as incomplete, never as a partial verdict.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -k "cost or confirm" -v`; `uv run python runs/ai/ledger-assistant/evals/run.py --live --split dev` with no confirm flag must exit non-zero and print the estimate.
**Done when**: no live call is reachable without the confirm flag (test with a fake adapter that raises if called).

#### Step 18: Live dev run (Ramsey confirms the cost)
**What**: Run the agent rung on the dev split. This is where the real token counts replace the estimate. **Stop and ask Ramsey for the € confirmation; the worker returns NEEDS_HUMAN with the estimate.** Report per-stratum `k/n [CP]`, cost per successful adjudication, instability.
**Test**: `uv run python runs/ai/ledger-assistant/evals/run.py --live --split dev --confirm-eur <x>`.
**Done when**: cost <= ceiling; no F0 verdict printed (dev split).

#### Step 19: Powered held-out run and the F0 verdict
**What**: Heuristic and agent on the same ≥ 600 tail items of the held-out seed, agent 3 passes (Open Question 1), with the sensitivity sweep (Open Question 2). `verdict()` computes (a) the paired-bootstrap coverage-gain 95% CI lower bound > 0 and (b) agent CP upper bound on confident-wrong ≤ the heuristic's. A sign flip anywhere on the sensitivity curve is reported as the headline. **Needs Ramsey's per-run cost confirmation.**
**Test**: draw the seed (A2), then three invocations, each confirmed: `uv run python runs/ai/ledger-assistant/evals/run.py --live --split heldout --pass <1|2|3> --confirm-eur <x>` (A7); verdict over all three (A5).
**Done when**: the report prints a verdict with `k/n [CP]` and the frozen hash, or "not run: <why>".

#### Step 20: Apply the F0 branch and record the finding
**Files**: `src/ledger/policy.py` (a config flag `agent_for_matching`), `.claude/docs/DESIGN-finance-assistant.md` (Open Questions: answer the gap and recall questions), `docs/final-report.md`.
**What**: Per A6, the flag is already `false` from commit 3; only a passing verdict with no sensitivity flip sets it `true`. `REFUSED`, `NOT_RUN` or `incomplete` leave it `false` and are recorded as the finding with the reason. If the verdict fails, keep `agent_for_matching = false` (the agent is kept for `ask` / `explain` only) and record that as the finding; if it passes, record the intervals and the sensitivity range. Either is an interview answer. Update the end-state claim to what was measured.
**Test**: `uv run pytest runs/ai/ledger-assistant/tests -q`.
**Done when**: the claim in README matches the report. Commit 6.

### Test Plan

- **Per step:** the named command, run from the repo root with `uv run`.
- **Whole run:** `uv run pytest runs/ai/ledger-assistant/tests -q`.
- **Collection is nonzero (guards the silent-zero trap):** `set -o pipefail; uv run pytest --collect-only -q | grep -c '^runs/ai/ledger-assistant/tests'` (bare, through `testpaths`, A10) shows a count > 0 at every session end; Step 1 proves it, Step 9 re-proves it.
- **Dry-run plumbing, by subprocess:** `uv run python runs/ai/ledger-assistant/evals/run.py --dry-run`, exercised by `tests/test_ledger_evals.py` in a scrubbed env (no key, cwd `/`).
- **Neighbours not broken:** `uv run pytest runs/ai/marketing-comms/tests runs/ai/knowledge-graph/tests -q` after Step 1 and after each commit (marketing-comms must stay at its 318 passing tests; the one baseline kg failure is the only allowed red).
- **Lint:** `uv run ruff check runs/ai/ledger-assistant` and `uv run ruff format --check runs/ai/ledger-assistant`.
- **Bare suite:** `uv run pytest --tb=no -q -rf` at each commit; the set of failing test ids must be exactly `{runs/ai/knowledge-graph/tests/test_kg_retrieve.py::test_live_probe_returns_rows}` (compared by id, not count, A10).
- **Model-backed:** only Steps 18-19, opt-in, cost confirmed first, <= EUR 10 per run.

### Risks & Rollback

- **Risk: the gap is authored.** Mitigated by freeze + hash (Step 9), blind heuristic with an AST isolation test (Step 10), held-out seed gating (Step 5), sensitivity sweep (Step 19), and the harness refusal (Step 8). Residual: the blindness is a process claim; the report says so.
- **Risk: a bare-name collision on the shared `pythonpath`.** Mitigated by the single `ledger` package and the Step 1 neighbour runs. `evals` is never imported, only run by subprocess.
- **Risk: tests silently uncollected.** Mitigated by Step 1, Step 9, and the per-session collect-only line.
- **Risk: harness trusts its own fakes.** The fake rungs are hand-computed in the tests, and the oracle is the only code allowed to read `Truth`.
- **Risk: spend.** Opt-in flag, cost confirmation, a hard code ceiling, a running meter (Step 17).
- **Risk: Step 10 run by the wrong session.** Execute returns `NEEDS_DISPATCH`; the isolation test fails closed.
- **Rollback (A9):** every session ends committed, so rollback is `git revert` of the ledger commits
  or deleting the branch; never `rm -rf` over uncommitted work. By hand, equivalently: delete `runs/ai/ledger-assistant/`; revert the three `pyproject.toml` entries (`known-first-party`, `testpaths`, `pythonpath`); `uv remove scipy` (restores `pyproject.toml` and `uv.lock`). No persistent external state exists: the ledger stand-in is a local SQLite file under the run directory. Model spend from Steps 18-19 is not recoverable, which is why each run is capped at EUR 10 and confirmed first.

### Verification commands (exact)

```bash
set -o pipefail; uv run pytest --collect-only -q | grep -c '^runs/ai/ledger-assistant/tests'   # > 0, via testpaths (A10)
uv run pytest runs/ai/ledger-assistant/tests -q
uv run python runs/ai/ledger-assistant/evals/run.py --dry-run        # subprocess-tested; plumbing only
uv run pytest runs/ai/marketing-comms/tests runs/ai/knowledge-graph/tests -q
uv run ruff check runs/ai/ledger-assistant
```

### Open Questions

See the list at the top of this plan (1-5). Q2 and Q3 were resolved at the READY seat (2026-11-08). Q4 and Q5 carry the refined defaults (A9, A2). **Q1 is HELD: Steps 18-19 do not run until Ramsey sets the spend ceiling.**

---

## Open questions for Ramsey (superseded by Human seats above)

1. D1: (a), (b), (c), or the recommended (b) + thin (c)?
2. Which role is the interview for, AI engineer (agentic) or ML engineer? That shifts the
   weighting between C5 and C2/C3.
3. Is the interview date close enough that we stop at the design pack and skip the prototype?
4. Run name: `pennylane-reconciliation`, or something neutral like `ledger-assistant`?
   (A neutral name avoids putting a company name in a run directory.)

## Sources

- Pennylane AI pages: [pennylane.com/fr/intelligence-artificielle](https://www.pennylane.com/fr/intelligence-artificielle), [pennylane.com/fr/expert-comptable/ia](https://www.pennylane.com/fr/expert-comptable/ia)
- Autopilot webinar: [livestorm](https://app.livestorm.co/pennylane-accounting/webinaire-decouvrez-autopilot-de-pennylane-pour-automatiser-vos-flux-et-gagnez-en-productivite)
- Strategy summary (Autopilot / Copilot / Studio IA): [comptaonline](https://www.tiktok.com/@comptaonline/video/7654147888066383126)
- ML categorisation blog (2022): [pennylane.com/fr/blog/produit/machine-learning-categorisation](https://www.pennylane.com/fr/blog/produit/machine-learning-categorisation)
- ML Engineer, Embedded AI post (Sept 2026): [partech portfolio jobs](https://portfoliojobs.partechpartners.com/companies/pennylane-2/jobs/92602865-senior-machine-learning-engineer-embedded-ai)
- Stack: [Pennylane engineering on Medium (2021)](https://medium.com/pennylane-engineering/juliette-sinibardy-software-engineer-pennylane-780a0d2d5600), [Backend Engineer RoR post](https://jobs.lever.co/pennylane/8687aa08-4a92-4dc8-b33c-26fd1261fe66)
- Company overview: [Alexandre's substack](https://alexandre.substack.com/p/pennylane-the-financial-os-for-european)
- Funding and e-invoicing: [FF News €75M](https://ffnews.com/newsarticle/funding/pennylane-raises-e75m-to-become-the-preferred-solution-for-european-companies-and-accounting-firms-ahead-of-the-arrival-of-electronic-invoicing/), [CNBC via NBC](https://www.nbcsandiego.com/news/business/money-report/french-fintech-pennylane-doubles-valuation-to-2-2-billion-as-alphabets-venture-capital-arm-takes-stake/3796569), [parsers.vc $4.25B](https://parsers.vc/news/260122-pennylane-achieves-4-25-billion-valuation/), [e-invoice.app](https://www.e-invoice.app/vendors/pennylane)
- Financing: [Defacto × Pennylane](https://www.getdefacto.com/article/embedded-lending-pennylane-defacto)
- Germany: [tech.eu](https://tech.eu/2025/11/18/pennylane-launches-in-germany-plans-100-hires/)
