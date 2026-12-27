### Spec format — deep enough to build from, not just contract-check

For every plate in C3 and every platform module, produce a spec that carries both
the **engineering depth** (mechanism, rubrics, edge cases, decision rationale,
requirement trace) and the **build contract** (input/output types, delta rows,
test cases). A builder agent reads this single file and has everything it needs.

Write `.claude/specs/platform/{agents,services,infra}/<component>.md`:

```markdown
# <Component Name>
**Plate:** C3.<n> in docs/<project>-system-design.html
**Status:** <BUILT | BUILT NOT WIRED | SPECIFIED | GAP>
**Status note:** <one line: what exists, what doesn't, where code lives>
**PRD sections:** §<n>, §<n>

## Purpose
<What this component decides or produces. Why it exists — the problem it solves,
not just what it does. 2-3 sentences.>

## 1. <Primary mechanism>
<Deep description of how it works. The path a request takes, the algorithm,
the rubric, the taxonomy. Name the functions and files. Include findings
("the spec says X but the code does Y — carried as intentional / flagged as
divergence"). This is the section a builder reads to understand WHY the design
is shaped the way it is, not just WHAT it does.>

### <Subsection as needed>
<Tables (scoring rubrics, dimension definitions), edge cases, computed values.>

## 2. <Secondary mechanism / concern>

## Contract
- **Input:** <type name, fields, where it comes from — be specific about every field>
- **Output:** <type name, fields, where it goes>
- **Side effects:** <what it writes to the database, what it triggers>

## Rules
<The invariants — what must always be true. Include both mechanical rules and
design-intent rules.>
- <rule 1>
- <rule 2>

## HITL Tier
<Which tier and WHY — the rationale matters for future decisions.>

## Deterministic Fallback
<What happens when the model call fails. Is this a true fallback or the only path?
Name the function.>

## Dependencies
- **Imports:** <what this component uses, with file paths>
- **Imported by:** <what uses this component>
- **Data:** <tables it reads/writes, with migration references>

## Delta rows
- D<N>: <description> — <BUILT | SPECIFIED | GAP>

## Test contract
<Concrete test cases with acceptance criteria. Name the edge cases.>
- <test 1: specific input → expected output>
- <test 2: boundary case>

## Open questions
<Numbered. Each names who must answer and what it blocks.>
1. <question — *who*>

## Requirement Trace
<Full table: every requirement from prior art, where it came from, where it
landed, and whether it was carried, changed, or dropped — with rationale.>

| Old requirement | Source | Now at | Status |
|---|---|---|---|
| <requirement> | <source doc §section> | <current location> | Carried / Changed — <why> / Dropped — <why> |
```

### Spec depth rules

- **Read the code before writing the spec.** Grep for the function, read the file,
  name the line. A spec that describes code without reading it is fiction.
- **Name divergences.** When the code and a prior spec disagree, say so explicitly:
  "The spec says X; the code does Y. Carried as intentional / flagged as drift."
- **Record what was dropped and why.** A requirement that disappeared without a trace
  is a bug; one that was dropped with rationale is a decision.
- **The requirement trace is mandatory.** It is the audit trail from prior art
  to current state. Without it, the next person who reads the spec cannot distinguish
  "we decided not to do this" from "we forgot."
- **Open questions name their owner.** "TBD" is not an open question. "Should the
  intake auto-create a Business record? — PM" is.
- **One spec per component.** An agent gets one file. A service gets one file.
  Don't merge unrelated components; don't split one component across files.
- **Specs cite Delta rows.** Every open item maps to a D row in the design record.
- **Merge forward, don't flatten.** If a prior spec exists in `.claude/specs/`, read
  it and carry forward its engineering context, findings, and requirement traces.
  The new spec should be deeper than the old one, never shallower.
