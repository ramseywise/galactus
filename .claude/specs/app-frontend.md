# App Frontend — Conventions

**Durable question:** Where does the interface's look, loading behaviour and failure behaviour live, so that changing one of them is a change in one place, and what does a refactor of it promise to leave alone?

*Distilled from refactoring two applications on 2026-11-17 (see Worked examples). For any design with a browser or device UI, whether it fronts an agent or not. The wire contract between UI and server is `app-boundaries.md §2`; this spec is what the UI does with a reply once it has one.*

---

## 1. Tokens

1. **One token file holds every colour, type size and duration the UI repeats** (plus radii and spacing steps where the UI repeats them). Rules and components read tokens; nothing else defines a literal. *Reason: a value written in forty places is changed in thirty-eight.*
2. **A test or lint fails on a literal outside the token file**: hex colours, pixel font sizes, and raw durations in stylesheets and class strings. Comments are excluded. The same test also bans gradient-clip text (`background-clip: text`, `bg-clip-text`), `*-gradient(` values, `backdrop-filter` / `backdrop-blur`, box shadows with a blur of 60px or more, and `transition: all` / `transition-all`. *Reason: a token contract that only prose enforces is a naming convention (`CLAUDE.md`: encode it at the strongest layer).*
3. **The check must see every spelling of the violation.** Before trusting it, write the violation two ways (`#fff` and `#FFFFFF`, `font-size: 13px` and `text-[13px]`, a value inside a style attribute) and confirm it catches both, and that it ignores a comment. Include "the checks have teeth" cases in the test file. *Reason: a grep for one spelling reported clean while ten inline overrides accumulated (`verification.md §3`).*
4. **List the files the check does not cover** (an SVG that cannot read a CSS variable, data-driven colours set inline as one custom property) with a reason each. *Reason: an unlisted exception is a hole; a listed one is a decision.*
5. **Data-driven colours enter through one custom property** set by the component, with the palette in one module. *Reason: it keeps rule 2 true without an exception per component.*
6. **Both themes, if there are two, are checked for contrast in a test** over the token values. *Reason: the token file is the only place contrast can be checked once.*
7. **Breakpoints are named constants shared by CSS and script**, or the rule says they change together. *Reason: a media query and a `matchMedia` string that disagree is a layout that works in one and not the other.*

## 2. Primitives

1. **A small set of primitives with named variants** (button, chip, card, field are enough to start). A variant is a named, typed option, not a class string passed in. *Reason: a closed set is enumerable; a free string is not.*
2. **A variant is added when a look recurs three times.** One or two occurrences stay as they are. *Reason: two is a coincidence and three is a pattern, and extracting at one invents a variant nobody asked for.*
3. **A one-off stays raw and is listed** in the primitives file or the frontend doc, with where it is and why it is not a variant. *Reason: the list is what turns "not migrated" into "decided", and it is where the next recurrence is noticed.*
4. **Moving a call site onto a primitive must render the same output.** A variant is lifted from the class strings of the call sites it replaces, and a test pins that each variant reproduces them. *Reason: otherwise adopting a primitive is a redesign that no reviewer was asked to approve (§6).*
5. **Count before you plan.** A migration plan that says "N buttons" re-counts N with a command before work starts (`verification.md §11`). *Reason: a roadmap said 112 where there were 103.*
6. **No default that does the surprising thing**: a button primitive has no default `type`, or defaults to the safe one, and says which in a comment. *Reason: a raw button in a form submits, and a primitive that hides that moves the bug.*

## 3. Resources, errors and writes

1. **One resource shape for loading, error and retry**: `{ data, error, loading, retry }` from every data hook, and one component that renders a failure with its retry. *Reason: five screens with five loading conventions have five bugs.*
2. **A failed background refresh never replaces data already on screen.** The error shows only while there is nothing to show. *Reason: the user's page vanishing because a poll failed is the worst available answer to a transient fault.*
3. **Validate every reply at the one boundary** (`app-boundaries.md §2.5`); a shape failure takes the same path as a network failure. *Reason: a stray reply must not crash a render.*
4. **An error boundary per route** (and a global one), resetting when the route changes. *Reason: one component's throw should cost one view, not the app (`typescript.md`).*
5. **Optimistic writes show at once, keep one write in flight per key, and roll back on refusal with a visible message.** The view is derived from what the server confirmed plus what the user last asked for, not from a snapshot to restore; the last press is the last write; a press that lands back on the confirmed state sends nothing; a refused write drops the wish rather than reverting to an older picture. The store has no UI framework inside it and is tested in plain Node. *Reason: two quick presses with a snapshot-restore design can undo a write that succeeded.*
6. **A rollback is never silent.** The user sees that it did not save, in the place they acted. *Reason: an item that quietly un-saves reads as a bug in the user's memory, not in the app.*
7. **Every loading state has an end**: a timeout, an error, or data. *Reason: a spinner that waits forever is an error nobody renders.*

## 4. Accessibility

1. **A static accessibility lint is on and blocks** (for React, `jsx-a11y` rules as errors), alongside the no-floating-promises rule. *Reason: cheap, deterministic, and catches the label and role mistakes that review misses.*
2. **An automated check runs against rendered pages** (an axe-based test in the browser test suite, on the main routes and states: empty, loading, error). *Reason: lint reads source; only a render sees composed output.*
3. **State the limits where the check lives.** Lint sees JSX it can read, not what a component renders from props. An automated rendered check finds a minority of real problems: it cannot judge whether alt text is meaningful, whether focus order makes sense, whether a custom widget is usable by keyboard or screen reader. Neither check is a pass for accessibility; both are floors. Name the manual pass (keyboard-only walk, screen reader on the main flow) as not done until it is done. *Reason: a green check that readers take for "accessible" is the failure `verification.md §6` describes.*
4. **Contrast is covered by §1.6, focus is visible, and motion honours the reduced-motion preference** through a token. *Reason: these are token-level facts and can be tested once.*

## 5. Splitting a large component

1. **A split is a pure move.** Cut along existing seams, keep names and props, re-export from the old path so importers do not change, and change nothing else in the same step. Do the logic extraction in its own step. *Reason: a diff that moves and edits cannot be reviewed as either.*
2. **Extracted logic gets tests before or with the extraction**: pull a pure function out of the component, and test it in plain Node. *Reason: the logic was untestable inside the component; extraction is what makes it testable, so it should be tested.*
3. **Prove "same behaviour" with the highest rung available** (`verification.md §10`): types and existing tests first, a render or screenshot comparison where there is one. *Reason: the move is only pure if something can say so.*
4. **Stop where a further split would change behaviour**: where state would have to be lifted, an effect's timing would change, or render order, keys or memoisation would differ. Leave that part whole and write down why. *Reason: the next split is a redesign, and it should be asked for as one.*
5. **The same applies to server modules.** A large module is split behind a barrel as a pure move, importers keep the old path, and a test or build confirms nothing else moved. *Reason: the barrel is what makes the move invisible to callers.*

## 6. A refactor does not change what renders

A change that would alter what a user sees (spacing, a colour, a copy string, an element's role, focus order, a loading state) is a **design decision, not a refactor**. Stop, list it, and put it to the owner; do not fold it into the refactor because it looks like an improvement. When a refactor needs one (two near-identical variants that differ by one pixel), the choice is recorded as a decision with the alternative (`decision-record-shape.md`), and the refactor is split around it. *Reason: the owner approved a restructure, not a restyle, and a reviewer cannot tell the two apart in a diff.*

---

## Stack notes

**TypeScript (Next.js, React, Tailwind).** Tokens live in one theme block in the global stylesheet (Tailwind v4 `@theme`), declared `static` if utilities and plain CSS both read them. Primitives are typed components taking a discriminated `variant` and `size`, with class strings in a map. Route-level errors are `error.tsx` per route segment plus `global-error.tsx`. Hooks that fetch return the §3.1 shape; replies are parsed with the shared zod schemas. Optimistic stores are plain modules bound with `useSyncExternalStore`. Lint: `eslint-plugin-jsx-a11y` and `@typescript-eslint/no-floating-promises`. Tailwind arbitrary values (`text-[11px]`) are literals: either lint them or name them as tokens.

**Python (FastAPI backend, server-rendered or no UI).** Python has no UI rules of its own. If the Python app serves a UI, that UI is TypeScript or plain HTML and these rules still apply to it: tokens in one stylesheet, the literal check as a test in whatever runs the frontend tests. A Python template engine does not exempt inline styles from §1.2. Replies the UI consumes come from pydantic response models (`app-boundaries.md`).

**Mixed repo.** The UI package owns tokens, primitives and the resource shape; the API side owns the contract. The UI's reply schemas are generated from or checked against the API's schema (`app-boundaries.md`, Stack notes), and the frontend test suite includes the §1.2 check and the §4.2 render check. Do not duplicate tokens into the Python side (for example email templates or generated PDFs); export them from the token file in a build step, or accept and list the duplication as a one-off (§2.3).

## Worked examples

- librarian (`/Users/ramsey-wise/workspace/librarian`): `app/src/theme/tokens.css`, `app/src/theme/ui.css`, `app/src/theme/__tests__/stylesheets.test.ts` (fails on a hex colour outside the token file, with "the checks have teeth" cases); `app/src/hooks/resource.ts` (`Resource<T>`; a failed background refresh keeps data); `docs/frontend.md` (rules, primitives catalogue, breakpoints that change together, error boundary, checks).
- kiez (`/Users/ramsey-wise/workspace/kiez/web`): `app/globals.css` (token contract in the `@theme static` block, the one added type size with its call-site count); `components/ui/` (`Button`, `Chip`, `Card`, `Field` with named variants lifted from call sites, `__tests__/ui.test.ts` pinning that variants reproduce them); `lib/client/optimistic.ts` (optimistic store); `lib/venues.ts` with `lib/venues/` (a barrel over a split module); `app/(app)/error.tsx` and `app/global-error.tsx`.
- Both are uncommitted working trees; cite paths, not commits. kiez states its token contract in the stylesheet but this spec's literal check (§1.2) is demonstrated in librarian only.

## When this does not apply

- **A spike, or a prototype before `proto-harden`**: no primitives, no token test. Keep the colours in one place from the start (it is free), and defer the rest.
- **A CLI-only tool or a service with no UI**: none of this applies.
- **A third-party UI kit owns the look** (a component library with its own theme): the token file is the theme configuration, §1.2 applies to code outside the kit, and §2 applies only to what you wrap.
- **A single page or a landing site**: §3.5 and §5 rarely apply; §1, §3.1 to §3.3 and §4 still do.
- **A design that is not settled**: do not extract primitives from a look that is about to change (§2.2).

## Not verified

- That the accessibility check described in §4.2 finds what it is claimed to: librarian's `app/src/components/__tests__/a11y.test.tsx` runs axe on four components in jsdom with colour contrast off, not on full pages in a browser, and kiez has none.
- That a screenshot comparison proves a pure move (§5.3); neither example shows one.
- The "three occurrences" threshold is a rule of thumb, not a measured one.
