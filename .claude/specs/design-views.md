# design-views.md — how a system design is drawn so it can be checked

**The question this answers:** when a design is written or drawn (a spec, a `DESIGN.md`, an
Excalidraw deck of a repo), what must each view contain so that a reader can check it
against the code and act on it without asking the author?

**Load when** writing the views of a design: `/proto-scope` (the `DESIGN.md`),
`/proto-design` (the spec), or a deck of a system that already exists. It does not replace
the layer refs; they say what to decide, this says how the result is shown.

**Where it comes from.** Two decks of the same repo were compared on 2026-11-19. The first
had six frames, a diagram on the left and talking points in a panel on the right. The
second (`designs/projects/kiez/kiez2.excalidraw`, the reference) has fourteen frames and no
panel. The rules below are the differences that made the second one usable.

## 1. The rules

1. **One question per frame, and as many frames as the system has parts.** A frame that
   answers two questions gets split. Frame height follows the content; nothing is shrunk
   to fit a fixed slide. Use the views in §2 that the system actually has, and leave out
   the ones it does not have: a deck padded to a fixed count hides which parts are real.

2. **The facts are inside the boxes.** No side panel of talking points. A box has a name
   on its first line and then the exact values: file path, function, constant, version
   string, limit, schedule, threshold, model id. "Rate limited" is not a fact; "120 a
   minute per caller, 300 per IP, fixed 1-minute windows in `rate_limits`" is. If the
   value is not known, the box says "not measured" or "not set", which is also a fact.

3. **Say what it was checked against.** The first frame names the commit and the date.
   Each frame's subtitle is one or two sentences stating what the frame claims, so a
   reader can disagree with it. Where the docs and the code differ, draw the code and
   note the drift.

4. **Built and not built never look alike.** Everything proposed, missing or unwired is
   purple with a dashed border, and nothing else is. A proposal has a stable id (`P1`,
   `P2`, …) that never changes between versions. It appears twice: as a small purple box
   in the frame where the gap hurts, and in the last frame with three cells, *today*,
   *the change*, *the cost*, listed in the order to do them. The last frame's title says
   that none of it is built.

5. **Every step states which way it fails.** Fails open, fails closed, degrades to a named
   code path, or raises to the caller. One frame then walks failure dependency by
   dependency in three columns: what fails, what happens today (read from the code), the
   gap or the decision. A cell in the third column is empty when there is no gap.

6. **Say what is off.** Flags that are false, weights that are 0, arms that are null,
   evals that report but gate nothing, code that exists and is never called. A reader who
   sees a momentum term in the score needs to see `MOMENTUM_WEIGHT = 0` next to it.

7. **Decisions carry their cost and their exit.** Each decision has an id (`D1`, …) and
   four cells: the decision, why, what it costs, what evidence would reopen it. "Nothing
   foreseen" is an allowed answer to the last one. A decision with no cost named has not
   been examined.

8. **The data model is grouped by who writes.** Tables or files in clusters, each cluster
   headed by its one writer, one line per table saying what it holds. Below them, the
   rules the schema holds whatever the code does (append-only, merge never delete, one
   current version, uniqueness).

9. **One frame closes the loop.** Data in, the request, what the user does, and where
   that comes back in, on one page, with the other frames referenced by number. It ends
   with what does *not* flow back (for example: interactions never change content).

10. **No target is invented.** A latency, recall or availability figure appears as built
    only if something in the repo measures it. Otherwise it is a purple box that names
    where the number would come from. A suggested starting value is shown in brackets and
    marked as not adopted.

11. **Colour means kind, and the legend is on the first frame.** Blue: code in this repo.
    Green: ranking or ML logic written as plain code. Yellow: a model call (costs money,
    can be refused). Grey: a store or an outside service. Red: a person. White: a note or
    a consequence. Purple dashed: not built.

12. **Review claims that were checked and rejected are kept.** When a review suggested a
    change and the code already does it, or the suggestion was declined, the last frame
    lists the claim and the reason. Otherwise the next review raises it again.

## 2. The views

Pick from these, in this order. The names are for the reader's question, not for a layer.

| View | The question it answers | Skip when |
|---|---|---|
| Context and deployment | What runs, where, and who calls whom? Legend lives here | never |
| Module map | Which entry points exist and which module owns what? | one file |
| Main request path | What happens, in call order, on the request most users make? With failure direction per step | never |
| Core logic | How is the answer computed (retrieval, ranking, model, gate)? Formulas and constants | never |
| Other surfaces | Which other ways into the same data exist, and what do they share? | there are none |
| Batch pipeline | What runs on a schedule, who can start it, what happens when a run fails? | no batch work |
| Where a model writes | What may the model emit, what is checked before a token is spent and after? | no generated content |
| Data model | Who writes each table, and which rules does the schema hold? | no store |
| Operations | What stops a bad change, a runaway bill, or lost data? Which evals gate | never |
| The whole loop | How do the frames connect, and what does not flow back? | fewer than five frames |
| Failure behaviour | Dependency by dependency: what happens today, and the gap | never |
| Decisions | What was chosen, why, at what cost, what reopens it | never |
| Contracts and targets | Identity, lifecycles, recovery; what is measured and what is not | prototype with no users |
| Proposed changes | Today, the change, the cost, in order; rejected review claims | nothing proposed |

## 3. In a written design

The same rules apply to prose and tables; only the colour rule has no equivalent.

- A design for a system that does not exist yet is all "not built". Rule 4 then reads:
  keep what is decided apart from what is deferred, and give each deferral an id and the
  event that reopens it.
- The Key Decisions table gains the cost and the reopen condition (rule 7).
- "What breaks first" becomes a table by dependency with the fail direction (rule 5),
  starting with the dependency whose failure costs most.
- Targets carry their source of measurement, or they are marked "to be measured" with
  the suggested value in brackets (rule 10).

## 4. Building a deck

`designs/system-design-round/_tools/deck/frames.py` lays out frames from a content file
(`asbuilt_<name>.py`): columns of boxes, tables by row, and lanes for the loop. It reports
text that overflows a box or leaves its frame. Change a deck by editing the content file
and rebuilding. The interview decks in `designs/system-design-round/examples/` follow a
different template (`board-guide.md`, nine timed slides with a talking-point panel); that
one is for presenting against a clock, this one is for a reader with the code open.

## Not verified

- That rule 10 sits well with `/proto-scope`: its Evaluation table asks for a target per
  metric at design time. Read together, a design-time target is a proposed gate with its
  "How measured" cell filled, not an as-built claim; no design has been written under
  both rules yet.
- That fourteen views suit a system much larger than kiez (34 tables, 31 route files).
  Only that one reference deck exists.
- `frames.py` has been run for atlas, librarian and one design of a system that does not
  exist (`examples/document-assistant`, under the §3 reading of rule 4). No other deck.
