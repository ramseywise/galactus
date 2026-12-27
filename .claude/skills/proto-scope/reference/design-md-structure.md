## DESIGN.md structure

```markdown
# System Design — [project_name]

**Date:** YYYY-MM-DD
**Status:** Draft / Confirmed / In-build

---

## Problem + Success Criteria

[1–2 sentences: what problem, who has it, what's the current workaround]

**POC demo target:** [What does someone see in a 5-minute demo that makes them say yes?]

**Naive baseline:** [What's the non-AI alternative (do nothing / keyword search / manual
process), and what must the AI beat, by how much, to justify itself?]

---

## Actors

| Actor  | Type                       | What they do today | What the AI does for them |
| ------ | -------------------------- | ------------------ | ------------------------- |
| [name] | [internal/external/system] | [current state]    | [AI's role]               |

---

## System Context (C4 Level 1)

[One paragraph or lightweight mermaid diagram: people + systems + connections.
Don't draw what doesn't exist yet. Containers, components and the code tree (C4 levels 2 to 4)
are drawn by `/proto-design` (its Stage 0e), not here; `design-views.md` rule 13 says what each
level must carry.
Mark anything that already exists as built and everything else as proposed; the two must not
read alike. See `.claude/specs/design-views.md` rule 4.]

---

## MVP Scope

**In:**

- [concrete deliverable]
- [concrete deliverable]

**Out (explicitly):**

- [what we're NOT building in POC]

**Open (decide before sprint 1):**

- [decision that's blocking build but not resolved yet]

---

## Key Decisions

| Decision                               | Status                                | Choice   | Rationale (chose X over Y, gave up Z)                                                    |
| -------------------------------------- | ------------------------------------- | -------- | ---------------------------------------------------------------------------------------- |
| Auth/identity                          | Resolved / Open / Deferred(<trigger>) | [choice] | [alternative considered] — chose this because [reason]; accepted cost: [what we gave up] |
| Data model ownership                   | Resolved / Open / Deferred(<trigger>) | [choice] | [same shape]                                                                             |
| AI approach (retrieval/gen/automation) | Resolved / Open / Deferred(<trigger>) | [choice] | [same shape]                                                                             |
| [other]                                |                                       |          |                                                                                          |

**Rationale authoring rule.** A rationale that only records _provenance_ ("set at
scaffold time", "from design.yaml") is not a rationale — it says what happened, not
why. Every hand-authored row names at least one real alternative and the cost of not
taking it. If no alternative was genuinely considered, write "no alternative
considered" rather than inventing one; that is itself useful signal at review.
A Resolved row also says what evidence would reopen it ("nothing foreseen" is allowed):
a decision with a cost and no exit gets reversed by accident, or never.
The generated rows between the `design-table` markers are exempt — they are a
rendered view of `design.yaml` and provenance is the correct content there.

Status semantics: `Deferred(<trigger>)` records the default choice now and names
the concrete event that reopens the decision. A Deferred without a real trigger
counts as Open. Open items block the G1 gate; Deferred items don't.

---

## Open Questions

- [question] — _revisit:_ [trigger or date] — _close via:_ [/research, /parallel-research, or a named person]

---

## Evaluation

| Metric                                 | Target       | How measured                               |
| -------------------------------------- | ------------ | ------------------------------------------ |
| [e.g. hit_rate]                        | [e.g. ≥ 0.8] | [e.g. `make eval-heuristic` vs golden set] |
| [risk-derived metric, from Tier 5 Q13] |              |                                            |

[These become `evals/targets.yaml` in the generated project — `make eval-gate`
fails when a metric drops below target. Derive at least one row from each of
the top risks named in Step 5, and one from the naive baseline (what margin
over the baseline justifies the AI).]

---

## Non-Functional Constraints

- **Data classification:** [public / internal / restricted / secret]
- **Multi-tenancy:** [required / not required — enforcement mechanism if required]
- **Operator model:** [who runs this, budget, volunteer vs. dedicated]
- **Scale:** [expected load, SLA if any]
```

**How the sections are written.** `.claude/specs/design-views.md` holds the rules for a
design a reader can check; read it before Step 6 writes the file. For `DESIGN.md` they mean:

- Exact values where they are known (a volume, a limit, a budget), and "to be measured" with
  its source where they are not. A target in the Evaluation table is a proposed gate, and
  its "How measured" cell is not optional.
- "What Breaks First" is written by dependency: what fails, which way the design fails
  (open, closed, degrades to what), and the gap.
- Each Open or Deferred item gets a stable id (`P1`, `P2`, …) that the spec and the plan keep.
- If the design is for a system that partly exists, say which commit and date it was read
  at, and keep built apart from proposed in every section.
- When the design is drawn (a deck rather than the one context diagram), use that ref's
  view list: one question per frame, the facts inside the boxes.

---
