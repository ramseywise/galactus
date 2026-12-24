# Decision Record — Shape

**Durable question:** When a design settles a choice, how is it written down so a later reader can tell what the user decided from what the builder picked, and can change the second without reopening the first?

*For the files under `.claude/docs/decisions/` (see `ml-frame-sourcing-decisions.md`, the worked example). A record is evidence of a decision, not a convention: it lives in the repo that made the decision, and this file only fixes its shape.*

---

## 1. Two kinds of entry, never mixed

| Kind | What it is | Written as | Who may change it |
|---|---|---|---|
| **User decision** | A choice the user made or ratified | Dated, with their words quoted, and what they were choosing between | Only the user. A builder who disagrees records dissent (§4) and proceeds |
| **Implementation choice** | A choice the builder made inside the room a user decision left | Plain statement plus the alternative not taken and why | The builder, freely, as long as no user decision above it is violated |

The reason for the split: the two get read with different authority. A user decision is a
constraint that outlives the build; an implementation choice is the current best answer and
should be easy to overturn. When they share a paragraph, the next builder either treats a
passing choice as sacred or treats a stated requirement as a preference. Keep the quote
verbatim and dated (`2026-08-18: "Kaggle if available, synthetic if not"`), because a
paraphrase is already an implementation choice about what the user meant.

An entry the user never actually answered (a default taken on their behalf, an obvious
reading) is an **implementation choice**, labelled as such, even if it was proposed to them.
Only a recorded answer or an explicit ratification promotes it.

## 2. Fields per row

`# · Decision · Proposed default · Outcome · Reversibility · Notes`

- **Outcome** is one of *Confirmed*, *Overridden → what the user chose*, *Resolved as a
  consequence of #n*, *Not taken (and why)*. Overridden is the case that matters most: it
  proves the proposal was shown and the user's answer differed.
- **Reversibility** is a class (§3), stated for the decision as taken, not as proposed.
- **Notes** carry the reason in a sentence and any pointer to code or docs the decision binds.

## 3. Reversibility classes

| Class | Meaning |
|---|---|
| **Trivial** | Rerun, delete, or edit a line |
| **Costly** | Reversible, but work is lost or an external commitment is touched |
| **Irreversible** | Cannot be undone: data deletion, external write, destroyed evidence |

Irreversible and evidence-destroying choices are always asked open, never settled by a
proposed default. When one choice has two reversibility readings (keeping is trivial,
deleting is irreversible), record both and say which was taken.

## 4. Dissent and supersession

- **Dissent** the builder raised and the user overrode is recorded under the decision, with
  the case against and the case for, not to relitigate it but because the design doc would
  otherwise carry only the outcome.
- **Supersession** is a new dated entry that names the one it replaces; the old entry stays,
  marked superseded. Never edit a user decision in place: the history is what makes the
  record auditable.

## 5. Where it sits against conflicts

A dated user decision in a record is step 1 of the conflict order in `CLAUDE.md`: when a spec
and a record disagree, the record wins until the user says otherwise. That is also why an
implementation choice must never be written into a record as if the user had made it.
