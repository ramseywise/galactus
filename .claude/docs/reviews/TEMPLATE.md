# Review: <target>

**Date:** YYYY-MM-DD
**Target:** <the doc, plan or diff reviewed, with path>
**Skill:** <which review produced the findings>

## Findings

<The reviewer's findings, numbered, kept as written. Do not edit them to match what was
later decided; the disposition below is where the response goes.>

## Disposition

One row per finding, filled in after the response, so a reader can see where each one
ended up without rereading the report. A finding with no row is unanswered.

| Finding | Disposition | Decisive remaining check |
|---|---|---|
| F1: <short name> | **Fixed / Accepted / Deferred(<trigger>) / Rejected**, with the owning change or reason in a sentence | The one check that would settle it, or "none: closed by <test or commit>" |

Rules for the table:

- **Disposition** says what was done *in the document or code*, not what was intended. A
  paragraph added to a spec is "design clarified", not "fixed"; only an executed test or
  shipped change earns "fixed".
- **Decisive remaining check** is concrete and runnable (a named test, probe or
  measurement). If a finding is open and no such check can be named, say that: it means
  the finding is not yet understood.
- A rejected finding keeps its row and its reason; the dissent is part of the record
  (`.claude/specs/decision-record-shape.md §4`).

## Not verified

What this review could not evaluate or did not run, one line each, with the reason.
An empty list says "nothing", not "not looked at".
