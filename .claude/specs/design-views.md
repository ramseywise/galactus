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

**The visual reference** is the hand-made blueprint of DISKOE, kiez's predecessor
(`kiez/docs/diskoe-system-design.html`, 8 tabs, 44 plates), compared with the generated
kiez page on 2026-12-18. What it had that the generated pages lacked, and which §5 now
takes: product tabs before the technical ones, so a reader sees each product requirement
become a technical one; one tab per component holding its containers and its code
together; a thesis per tab; layer rows of coded cards ("A1 · UI / UX"); a chip key above
each figure; nested container groups and loop-back edges; a source line under each
plate; colour for kind and outline for state. What the generated pages had that it
lacked, and which stays: a commit stamp, computed counts, links that are checked, and a
build-queue row behind everything not built.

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

4. **Built and not built never look alike, and the border says which.** A thing is in one
   of four states, drawn by its outline and never by its colour (rule 11): **built**,
   solid; **built, not wired**, solid with a thick left bar and a `NOT WIRED` tag;
   **designed**, dashed with a `PLANNED` tag; **gap**, dotted on an empty fill with a
   `GAP` tag. The box keeps the colour of its kind, so a planned model call is still
   yellow. Every state but built has a stable id (`P1`, `q3`, …) that never changes
   between versions. It appears twice: in the frame where the gap hurts, and in the last
   frame (on the page, the build queue) with three cells, *today*, *the change*, *the
   cost*, in the order to do them. The last frame's title says that none of it is built.
   On the page the id is a build-queue row the pill links to. Decks drawn before
   2026-12-18 use purple dashed for every not-built thing; read it as "designed".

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

11. **Colour means kind, outline means state, and the legend is on the first frame.**
    Blue (`code`): code in this repo, rules, routes, workers. Green (`rank`): ranking or
    ML logic written as plain code. Yellow (`model`): a model call (costs money, can be
    refused). Grey (`data`): a store or table. Light grey (`ext`): an outside service.
    Pink (`person`): a person. White: a note or a consequence. State is rule 4's outline
    and tag. The page and the deck use the same rule, so a reader of one can read the
    other; the legend has two rows, "colour = what it is" and "outline = state", and each
    figure on the page repeats the part of it the figure uses as chips above the drawing.
    On the page the colours are the product's own where it has them (for kiez, the app's
    stone ground and series colours, `tokens` in §5.3).

12. **Review claims that were checked and rejected are kept.** When a review suggested a
    change and the code already does it, or the suggestion was declined, the last frame
    lists the claim and the reason. Otherwise the next review raises it again.

13. **Structure is shown at four zoom levels, one figure each, and no figure mixes two.**
    These are the four levels of the C4 model (Context, Containers, Components, Code).
    A table of modules is not a figure: each level is a drawing (boxes and arrows, or a
    tree for the code level) with its facts in a table underneath.

    | Level | Shows | A box is | Must carry |
    |---|---|---|---|
    | 1 Context | The system as one box, the people and outside systems around it | a person or a whole system | per actor: how it reaches the system, what authorises it, built or not |
    | 2 Containers | What runs and what stores, inside the system box | a process, a job, a database, a queue, a directory of files that one writer owns | per container: technology, who starts it, what it reads and writes, what crosses each arrow |
    | 3 Components | The parts inside one container | a group of modules with one responsibility | per component: its modules, what it owns, what it may call |
    | 4 Code | The folder tree of one container | a file | one line per file, its size or state, and the import rule with the test that enforces it, or "not enforced" |

    Draw every level the system has. A level that does not exist yet (no second process,
    one file) is stated in one line rather than drawn. Level 3 gets one figure per
    container that has more than about five modules. At level 4 the import rule is the
    point: which way dependencies may run, written so a test can check it. A design
    written before the code states the intended tree and rule and marks them not built.

14. **Who may do what is a table by principal.** One row per principal (each kind of
    user, each service identity, the model, an unauthenticated caller) and four columns:
    may submit, may read, may change, can cause. The model is a principal: its row says
    which tools it can call and which actions only code can take.

15. **The rules between components are written once, apart from the components.**
    Idempotency, ordering, concurrency, retries and what happens across each
    asynchronous boundary belong to no single box, so they get their own view. Each rule
    is marked built (with the test), specified, or deferred with its id.

16. **Every requirement points at where it is met.** A coverage table: requirement id,
    state (built, designed, gap), and the evidence (file, test, figure). A requirement
    with no row is a gap nobody has seen.

## 2. The views

Pick from these, in this order. The names are for the reader's question, not for a layer.

| View | The question it answers | Skip when |
|---|---|---|
| Context (C4 level 1) | Who and what is outside the system, and how does each reach it? Legend lives here | never |
| Containers (C4 level 2) | What runs, what stores, where, and what crosses between them? | never; one process and its files is still a figure |
| Components (C4 level 3) | Inside each container, which parts exist and which may call which? | a container of five modules or fewer |
| Code (C4 level 4) | Which file holds what, and which way may imports run? | never once code exists |
| Trust boundaries | Per principal: may submit, read, change, cause | one principal and no model |
| Main request path | What happens, in call order, on the request most users make? With failure direction per step | never |
| Core logic | How is the answer computed (retrieval, ranking, model, gate)? Formulas and constants | never |
| Other surfaces | Which other ways into the same data exist, and what do they share? | there are none |
| Batch pipeline | What runs on a schedule, who can start it, what happens when a run fails? | no batch work |
| Where a model writes | What may the model emit, what is checked before a token is spent and after? | no generated content |
| Data model | Who writes each table, and which rules does the schema hold? | no store |
| Rules between components | Idempotency, ordering, concurrency, retries, asynchronous boundaries | one synchronous process with no retry |
| Operations | What stops a bad change, a runaway bill, or lost data? Which evals gate | never |
| The whole loop | How do the frames connect, and what does not flow back? | fewer than five frames |
| Failure behaviour | Dependency by dependency: what happens today, and the gap | never |
| Decisions | What was chosen, why, at what cost, what reopens it | never |
| Contracts and targets | Identity, lifecycles, recovery; what is measured and what is not | prototype with no users |
| Requirements coverage | Which requirement is met where, and which is a gap | no written requirements |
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
- The structure figures (rule 13) are drawn, not typed, and not drawn by hand either:
  `docs/architecture.html` beside `docs/DESIGN.md` is generated from
  `docs/architecture.spec.json` by the renderer in §5. Box-drawing characters in a fenced
  block are not a structure figure, and the `DESIGN.md` points at the page's plates
  instead of repeating them. A mermaid block is acceptable only in a spec that has no run
  directory yet. `/proto-scope` draws level 1 only; `/proto-design` writes the page; the
  code plate is recomputed from the tree every time the page is rendered.

**Where rules 13 to 16 come from.** A design written on 2026-12-09
(`runs/ai/order-voice/docs/DESIGN.md`) was compared with a larger one organised by C4
level. The first had one figure that mixed context and containers, components only as
tables, no folder tree and no import rule, so a reader could not tell where a new module
belonged or what it was allowed to import.

## 4. Building a deck

`designs/system-design-round/_tools/deck/frames.py` lays out frames from a content file
(`asbuilt_<name>.py`): columns of boxes, tables by row, and lanes for the loop. It reports
text that overflows a box or leaves its frame. Change a deck by editing the content file
and rebuilding. Rule 4's states are `planned(item)` (dashed, text prefixed `PLANNED ·`),
`unwired(item)` (`NOT WIRED ·`) and `gap(item)` (dotted, `GAP ·`), each keeping the
item's kind colour. A repo with a system page (§5.1) builds its deck from the same
facts, in the same order: product, system, components, one frame group per component,
roadmap. The interview decks in `designs/system-design-round/examples/` follow a
different template (`board-guide.md`, nine timed slides with a talking-point panel); that
one is for presenting against a clock, this one is for a reader with the code open.

## 5. The architecture page

A design that has a directory gets one page, `docs/architecture.html`, generated from
`docs/architecture.spec.json`:

```bash
uv run python .claude/skills/proto-design/assets/render_architecture.py \
    <dir>/docs/architecture.spec.json          # writes architecture.html beside it
```

The split follows the repo's thesis. The author decides what the page says: which plates
exist, the claim each makes, which box sits in which grid cell, the state of each thing.
Code does what code can check: pixel layout, wrapping, arrow routing, the code plate
(`code_inventory.py` reads lines, exports, import layers, cycles and the tests that
import each file), the contents list, the tabs, and the checks. Never edit the HTML, and
never type a line count, an export list or a layer number into the spec. The renderer is
standard library only, so it runs from this repo against any other.

**What the renderer refuses** (exit 1, page still written): a link to an id that does not
exist; an arrow with no label; a figure with no finding; a plate with no claim; a pill
that is not `built` and points at no build-queue row (also on a card, layer card or step
`state`); a table row whose cell count differs from the head; an inventory path outside
its root; an unknown `tone`; a `code` or `spec` source path that does not exist under
`root`; a `tokens` value that is not a plain CSS value. On a system page also: no `root`,
a tab with no `title`. **What it warns about:** an arrow that crosses a third box, a
label that fits nowhere, a file with no purpose line, a step with no `fail`; on a system
page also a figure with dashed arrows and no `dashed` key, and a figure or inventory
plate that names no `code` or `spec` source. It also warns when the page contradicts
itself or leaves out a plate a builder needs: §5.5.

A page has one of two shapes. A **system page** (`"mode": "system"`) draws a whole
repository: §5.1. A **focus page** draws one component of a larger system in depth:
§5.2. A repo with a system page does not need focus pages; a component that needs more
than its tab holds gets one.

### 5.1 A system page

Built from the top down: who it is for and what it must do, then the system as one
figure, then where it runs, then one tab per component, then the plan. Three levels of
the page, never more: a reader who stops after the System tab has the whole design.

| Tab (`group`) | Plates | Rules it carries |
|---|---|---|
| **Overview** | Audience (layer cards, one per kind of user, what each may reach); Objective (a `thesis` and the two or three engineering bets the design rests on, as cards); Requirements: product requirement → technical requirement → where → state pill. The claim says why the partial rows are partial, by kind (waits on a screen, on data, on review, runs a weaker version) | 3, 6, 16 |
| **System** | The system in one figure (C1): stacked bands top-down (interface, the request path, the store, the offline work), a feedback rail on the right, every component's node linking to its tab. Read top-down for a request and bottom-up for the cost. Then Containers (C2): where each part runs, grouped by host. Then Components (C3): layer cards (offline, online, foundation), one per component, each linking to its tab | 2, 8, 9, 13, 14, 15 |
| **One tab per component** (Components) | A `lead` in four parts: **What it is**, **Runs in**, **reads**, **writes**. Then its main flow as a figure that draws behaviour (§5.2's test) with `steps`, each with a fail direction; its constants or rules as a table; its warts as a callout; then its code: an `inventory` with `include` set to its paths (C4). Each plate ends with the `code` it was drawn from | 2, 5, 6, 10, 13 |
| **Roadmap** | Milestones in order (what each delivers, what it waits on) and known issues. No state column: rows carry the ids the pills link to | 4, 7 |

**The plates a builder needs.** The tabs above say where things sit; this list says what
must be on the page somewhere. Each is claimed by a plate's `role`, and a system page
with a role unclaimed is warned. A role the system has no use for is named in `omits`
with the reason (`"omits": {"lifecycle": "nothing has a state; rows are written once"}`).

| `role` | The plate answers | Rule |
|---|---|---|
| `requirements` | What must it do, and is each thing done? | 16 |
| `context`, `containers`, `components` | What is it, where does it run, what are its parts? | 13 |
| `request` | What happens on one request, step by step, and where does each step fail to? | 5, 9 |
| `lifecycle` | What states can the main record be in, what moves it, which states a visitor sees | 2 |
| `data` | What is stored, grouped by who writes it | 8 |
| `trust` | Who may do what: one row per principal, the scheduler and the model included | 14 |
| `rules` | What holds between components: run twice, run at once, order, retries, the async boundary | 15 |
| `scope` | What is not being built, and what is believed but was not checked | 7, 12 |
| `roadmap` | The queue every not-built state links to | 4 |

The first page built without this list (kiez, 2026-12-18) had 25 plates, six of them file
tables, and none of `request`, `lifecycle`, `data`, `trust`, `rules` or `scope`. A reader
could find any file and could not say what state a venue is in.

**One id scheme a reader has to hold.** Give an id to a thing only when something else
on the page cites it: requirements (`R1`), queue rows (`Q1`). Audience cards, bets and
component cards are not cited and take no `code`. A row id is printed on its row. The
renderer warns when one prefix numbers two lists, when a cited id has no row, and when a
page has more than three lettered schemes.

Each tab has a `title` (the tab's argument, a sentence); a component tab also has a
`lead`. Name each component for what it does (Ingestion, Enrichment, Recommendation),
not for where its files sit (Pipeline, Model-written data, Serving), and never name one
after the UI: pages that only render what a component returns are not a component.
Three to seven component tabs; more and the page needs focus pages. A component's code
sits on its own tab, not on a shared Code tab, so a reader reaches the files from the
part they are reading about. A component's code plate is a roll-up, or a file table of at
most 24 rows narrowed to the files its flow figure names; the renderer warns past that.
A component that both halves use (auth, limits, backups) is grouped as Shared, not under
one half.

**The one figure.** Lay it on a grid so every edge runs between adjacent or aligned
nodes or through the gap between two rows: the router draws L and Z paths and does not
avoid boxes. Two edges that end on one node side at the same x share a segment; drop
one and say it in a node line instead. Use at most one `around` edge.

**State.** Keep two states a reader can act on: built, and partial or planned with a
note saying what is missing. Relabel with `"states": {"partial": "PARTIAL"}` when "built,
not wired" would read as a defect, and set `legend_note` to say where a pill links.

### 5.1a A focus page

Four tabs, in this order. Use the plates the system has; a plate with nothing to say is
left out, and a level that does not exist is one sentence on the plate above it.

| Tab | Plates | Rules it carries |
|---|---|---|
| Architecture (C1–C2) | Context; containers; the main request path or pipeline, with what was measured; data model as cards grouped by writer; trust (figure, principal table, "code decides / model decides" table); failure by dependency and the rules between components | 2, 3, 5, 8, 13, 14, 15 |
| Components (C3) | **One plate per component**: a figure of its internal logic (its steps, branches and stores, not a box with its name in it), then a table with one row per part and a state pill, then what was measured, then its known wart as a callout. After them: the seams (each interface, its implementations, what "unavailable" means) and a module-group figure showing which group may import which | 5, 6, 13 |
| Code (C4) | The computed code plate: prose stating the import rule and the test that enforces it (or "not enforced"), the inventory, then "where a new file goes" | 13 |
| Roadmap (Δ) | Build queue (the only place a not-built thing is defined; rows carry ids), decisions, requirements coverage with targets, not verified | 4, 7, 10, 12, 16 |

Every plate opens with a claim a reader can disagree with, and every figure has a finding:
the one sentence to take from it, set in bold under the drawing. A caption that describes
the figure ("the containers and their connections") is not a finding.

**A component plate draws behaviour.** The test: could a reader who sees only this figure
say what happens to one request inside the component, and which branch it takes when a
step fails? A plate whose figure is the component's file list has failed it; the file
list is the code plate's job.

### 5.2 More than one container, one focus

On a repo with several containers a focus page has a **focus**: the component the design
is about. The rule is depth where the question is, counts everywhere else.

- Context and containers show the whole system, every container with its state.
- The request path, trust and failure plates follow the focus component's request, and
  name the other containers only where that request touches them.
- The components tab has one plate per part of the focus, plus one plate per neighbouring
  container the focus calls, drawn at the depth of "what it promises the focus".
- The code plate uses `"mode": "both"`: `include` lists the focus paths, read file by
  file; everything else is one row per directory (`rollup` depth), counted and not read.
  State that split on the plate. A 400-row file table is not a code map.
- A second focus is a second page (`docs/architecture-<focus>.spec.json`), not more tabs.
  When the repo already has a system page, the focus page is linked from that
  component's tab and repeats none of the system tabs.

Where the source of a component is missing from the tree (a plan describes it, the
branch does not hold it), the plate says so in its claim and every box is `planned` or
`gap`. Do not draw from a plan as if it were code.

### 5.3 The spec

Top level: `title`, `eyebrow`, `standfirst`, `checked` (commit and date, rule 3),
`meta` (`[[key, value], …]`), `intro` (`[{title, paras}]`), `principles`
(`[[principle, test], …]`), `tabs` (`[{id, label, mark, plates}]`). Optional: `mode`
(`"system"` turns on the system-page checks), `root` (the repository, relative to the
spec, against which `code` and `spec` paths are checked), `toc` (`false` leaves out the
contents grid on the first tab; each tab has its own side contents), `sidenav` (`false`
leaves those out), `tone_labels` (`{tone: label}` to rename a tone in the legend),
`tokens` and `tokens_dark` (`{"--t-code": "#2a78d6", …}`: CSS custom properties that
override the palette, so a page can wear the product's colours; values are checked to be
plain colours or lengths), `legend` (`"top"`, the default, keeps the legend above the
tabs on every tab; `"first"` prints it once on the first tab; `"none"` leaves it out),
`omits` (`{role: reason}`, §5.1). The masthead sits above the tabs.

A tab: `id`, `label`, `mark`, `plates`; optional `group` (a label in the tab bar before
the first tab of each group: Product, System, Components, Plan), `title`, `lead` (a
string or a list), `thesis`.

A plate: `id`, `num`, `title`, `claim` (required); `tag`, `toc`, `short` (a shorter
title for the side contents), `role` (one of §5.1's roles, or a list of them). Then, rendered in this order: `thesis` (`{is, gloss}`),
`layers`, `figure` with `finding` (required with a figure) and `caption`, `prose` (list
of paragraphs), `steps`, `inventory`, `tables`, `cards`, `callout` (a string, or
`{text, warn}`), and the source line from `code` and `spec` (a path or a list; a path
may end `:line` or `#anchor`).

- `layers`: `[{label, meta, cols, cards}]`, one row per layer: the label at the left
  ("Layer A · Surfaces"), a rule, `meta` at the right, then `cols` (default 3) cards.
  A card: `code` ("A1"), `kicker`, `title`, `desc` (required), `tone`, `state` (a pill
  string: `@planned:q3`), `link` (a tab or plate id).
- `steps`: `[{title, text, tone, state, fail}]`, a numbered row of tiles for a flow that
  is a sequence, not a graph. `fail` is rule 5's direction; a step without one is warned.
- `cards` take `code`, `tone` and `state` as layer cards do.

Text takes `` `code` ``, `**bold**` and `[text](#id)`. A table is `{title?, head, rows}`;
a row is a list of cells, or `{"id": "d3", "cells": […]}` to make it a link target; the
id is printed in capitals at the start of the row (`"show_ids": false` on the table
turns that off). A cell that starts with `@` is a state pill:

| Cell | Renders |
|---|---|
| `@built` | BUILT |
| `@planned:d3` | DESIGNED, linked to row `d3` |
| `@partial:d9 Anthropic path never called live` | BUILT, NOT WIRED, linked, with a note |
| `@gap!` | GAP that is deliberately in no queue row |
| `@planned\|Custom label` | the state's colour with another label |

A figure is a grid: `cols` (default 4), `gap` and `rowgap` in pixels, `aria`, then

- `nodes`: `id`, `c` and `r` (column and row, fractions allowed), `w` and `h` (span),
  `title`, `lines` (the exact values, rule 2), `state` (`built`, `partial`, `planned`,
  `gap`, or none for things outside the system), `kind` (`box`, `store`, `person`,
  `ext`, `note`: the shape), `tone` (`code`, `rank`, `model`, `data`, `ext`, `person`:
  the colour, rule 11; defaults from the kind: box → code, store → data, ext → ext,
  person → person), `link` (a plate or row id).
- `edges`: `from`, `to`, `label` (required), `dashed`, `both`. The router picks sides:
  left to right when the two boxes share a row, otherwise bottom to top. Override with
  `fs` and `ts` (`l`, `r`, `t`, `b`), move the bend with `mid` (0 to 1), and pin the
  label to a segment with `labelAt`. `around` (`below`, `above`, `left`, `right`) sends
  a loop-back edge outside every box on that side, and the figure grows to hold it;
  `curve: true` draws the edge as a curve along the same ports. Corners are rounded.
- `bands`: `label`, `c0`, `r0`, `c1`, `r1`, a titled region behind a group of boxes;
  `tone` tints it, `style: "solid"` draws a container group rather than a boundary.
  Bands nest.
- `dashed`: what a dashed arrow means on this figure ("loop-back, next run"); shown in
  the chip key above the figure.

Things learned drawing with it: at 5 columns and a 48 px gap a horizontal label holds
about six characters, so widen the gap or shorten the label; a vertical edge takes a
longer one. Lay the main path left to right on one row and hang stores and branches
below it. When an arrow would cross a box, move the box; routing hints are the second
resort. Render, read the warnings, fix the layout, render again until there are none.

An inventory: `src` and `tests` (paths relative to the spec), `alias` (for example
`{"@": "../web"}` for a TypeScript path alias), `mode` (`files`, `rollup`, `both`),
`include` (focus paths, relative to the root), `rollup` (directory depth), `purpose`
(by path or file name; the default is the file's docstring), `rollup_purpose` (by
directory), `rel_to` and `strip` (defaults: the nearest directory holding every listed
path, and the focus files' common prefix). Paths print relative to the root, never
absolute.

**A system with no code.** The code plate has no `inventory`. It carries a table of the
intended tree (layer, path, what it holds, a `@planned:<row>` pill), "where a new file
goes", and the tests a plan step owns before the code they guard. Tag it `C4 · NOT BUILT`
and say in the prose that the first plan step replaces the table with an `inventory`.

Things that cost a round trip on the first four pages, so they are written down:

- `finding` and `caption` sit beside `figure` on the plate, not inside it.
- `checked` is printed after the word "Checked"; do not start it with that word.
- A queue row with an id takes a bare `@planned` or `@gap` in its own state cell; every
  other pill names a row (`@planned:q3`). A partial state with a note is
  `@partial:q3 the note`.
- A band must contain at least one node; a band over an empty row is an error.
- `include` paths are relative to `rel_to`, and `rollup` depth counts from it.
  `src` and `tests` take directories, not files.
- A TypeScript alias key is the bare prefix (`"@"`, not `"@/"`).
- Layers and cycles are computed for Python and TypeScript. A cycle is a group of files
  that import each other in a ring, found as a strongly connected component; `import
  type` and `export type` are left out because they are erased at build. Only the files
  in a ring have no layer. (Before 2026-12-18 one ring removed the layer of everything
  above it, and type-only imports counted: kiez showed 38 cycles and has 4.)
- Purposes default to the docstring. TypeScript files and roll-up directories have none,
  so `purpose` and `rollup_purpose` are written by hand; the renderer lists each one
  missing.
- The renderer warns when an arrow crosses a box. It does not see two arrows or two
  labels on top of each other; only looking at the figure finds that.
- Where a component's source is on another branch, name the branch and commit in the
  claim and draw every box `planned` or `gap`.

### 5.4 Before it is called done

`verification.md` holds the ladder; for this page it is: the renderer reports 0 errors
and 0 warnings, the content checks of §5.5 included; the page has been opened (headless
Chrome with `--screenshot` and `#<tab>` reaches each tab) and each figure looked at, in
light and dark; no figure contradicts the code plate; `grep -c /Users/ architecture.html`
is 0; both readers of §5.5 have run and each finding is fixed or answered in the hand-off.

### 5.5 Reading it back

A page that renders is laid out. Whether it makes sense is a second question, and the
author is the worst person to ask: they fill every gap from memory. Three checks, in
order of cost.

**1. The renderer's content checks** (warnings, every render). They find where the page
disagrees with itself:

- a count in words that differs from what is under it: "12 stages" over five step tiles,
  "four signals" over a five-row table, "ten are live" over nine `built` pills;
- an id problem: one prefix on two lists, a cited id with no row, an undeclared scheme
  (`P16`…`P19` in text, no `P` rows), more than three lettered schemes;
- a band or tab titled "no model" that holds a node with tone `model`;
- a role of §5.1 that no plate claims, or one carried by prose alone;
- a file table of more than 24 rows on a system page.

A count check is a regular expression, so it reads "two more signals" as a count of the
table too. Reword the sentence; do not look for a way to silence the check.

**2. The cold reader** (`design-reader` agent). It gets the page as text and nothing
else, and answers twelve fixed questions a builder would ask. It reports what the page
does not answer, answers twice, or answers in a word it never defines.

```bash
uv run python .claude/skills/proto-design/assets/render_architecture.py \
    <dir>/docs/architecture.spec.json --text /tmp/page.txt --claims /tmp/claims.json
```

Hand it `page.txt` only: not the spec, not the repository path, not what the page is
meant to say. For a deck, hand it the exported PNGs.

**3. The claim checker** (`design-claims` agent). It gets `claims.json` (every sentence
with an absolute or a number, with the `code` its plate names) and the repository, and
looks for one counter-example to each. A page says "no step calls a model" in a tab
title; the checker is what finds the step that does.

Run 2 and 3 in parallel, after 1 is clean. Each finding is fixed in the spec or, where
the reader is wrong, answered in one line in the hand-off. Neither agent edits anything.
A finding of the kind "the code does X and the page says Y" where the code is the wart
becomes a queue row, not a softer sentence.

## Not verified

- That rule 10 sits well with `/proto-scope`: its Evaluation table asks for a target per
  metric at design time. Read together, a design-time target is a proposed gate with its
  "How measured" cell filled, not an as-built claim; no design has been written under
  both rules yet.
- That this view list suits a system much larger than kiez (34 tables, 31 route files).
  Only that one reference deck exists, and it predates rules 13 to 16.
- `frames.py` has no tree layout for the code level; decks do not get rule 13's level 4.
- The §5 inventory reads TypeScript by regular expression: barrel re-exports and computed
  imports are not followed, so "used by" and "tests" undercount there.
- The §5 page has not been opened in a browser other than Chrome, nor printed.
- The §5 page has been generated for four systems (order-voice, librarian, kiez and
  document-assistant, the last with no code). Order-voice and document-assistant were
  viewed tab by tab in dark mode; librarian in part; the kiez page was rendered clean but
  not looked at. Light mode has not been viewed for any of them.
- §5.5's content checks were written against one page (kiez) and run on two others
  (order-voice, document-assistant), where they raise warnings nobody has triaged. The
  count check has known false positives on sentences that mention a number near a noun
  from the table head. The two reader agents have been run once each, on kiez.
- The system page (§5.1) has been written once, for kiez on 2026-12-18. The tab structure
  and the plate types come from one hand-made page (DISKOE); whether nine tabs suit a
  system half kiez's size, or twice it, is untested.
- After the 2026-12-18 renderer change the four earlier pages render with the same
  errors and warnings as before, but they now wear the stone palette and kind colours,
  and nodes without a `tone` are blue. None was re-read for meaning.
- The "system with no code" form has been used once (document-assistant).
- `frames.py` has been run for atlas, librarian and one design of a system that does not
  exist (`examples/document-assistant`, under the §3 reading of rule 4). No other deck.
