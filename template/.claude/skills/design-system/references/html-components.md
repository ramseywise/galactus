### Design system

Confirm with the user whether the project has an existing brand palette before rendering
the first HTML. If not, use a clean default:

- **Fonts:** Inter (body), a serif for headings, a monospace for code/labels
- **Palette:** choose a primary and accent color that distinguish from generic templates
- **Radius:** `--radius: 14px` for containers, `100px` for pills
- Both light and dark section themes via CSS custom properties
- Accessibility: `prefers-reduced-motion`, `:focus-visible`, keyboard navigation, ARIA roles on tabs

### Component contract — copy these, don't reinvent them

The house style is not just tokens. These four components are what make the document a
design record rather than a styled page.

**Plate head** — carries the C4 altitude:

```html
<section class="plate" id="c1">
  <div class="plate-head">
    <span class="plate-num">C1</span>
    <h2 class="plate-title">System Context</h2>
    <span class="plate-tag">zoom: the whole system as one box</span>
  </div>
  <p class="plate-sub">One paragraph: what this plate claims, and why it matters.</p>
  <!-- figure, then facts table -->
</section>
```

```css
.plate { margin-bottom: 76px; scroll-margin-top: 92px; }
.plate-head { display: flex; align-items: baseline; gap: 16px;
              border-bottom: 1px solid var(--ink); padding-bottom: 10px; margin-bottom: 10px; }
.plate-num  { font-family: "IBM Plex Mono", monospace; font-size: 12px; font-weight: 600;
              letter-spacing: .08em; color: var(--accent); padding: 3px 8px;
              background: var(--accent-soft); border-radius: 6px; flex: none; }
h2.plate-title { font-family: var(--heading-font), Georgia, serif; font-weight: 500;
                 font-size: clamp(1.5rem, 3vw, 1.95rem); letter-spacing: -.012em;
                 margin: 0; flex: 1; }
.plate-tag  { font-family: "IBM Plex Mono", monospace; font-size: 11px;
              color: var(--ink-faint); flex: none; }
.plate-sub  { color: var(--ink-faint); font-size: .935rem; margin: 0 0 30px; max-width: 74ch; }
```

**Figure frame** — the wrapper that keeps wide diagrams legible on mobile:

```css
figure { margin: 0 0 28px; background: var(--surface); border: 1px solid var(--rule);
         border-radius: var(--radius); box-shadow: var(--shadow); overflow: hidden; }
.fig-scroll { overflow-x: auto; padding: 26px 24px 8px; }
figure svg  { display: block; width: 100%; min-width: 640px; height: auto; }
figcaption  { font-size: .875rem; color: var(--ink-soft); padding: 14px 24px 18px;
              border-top: 1px solid var(--rule-soft); background: var(--surface-alt); }
figcaption b { color: var(--ink); font-weight: 600; }
.svg-title { font-family: "Inter", sans-serif; font-size: 12.5px; font-weight: 600; fill: currentColor; }
.svg-label { font-family: "IBM Plex Mono", monospace; font-size: 11px; fill: currentColor; }
.svg-edge  { font-family: "IBM Plex Mono", monospace; font-size: 9.5px; fill: currentColor; opacity: .72; }
.svg-band  { font-family: "Inter", sans-serif; font-size: 10px; font-weight: 600;
             letter-spacing: .12em; fill: currentColor; opacity: .5; }
```

**Tab bar** — the mark names the altitude the tab covers:

```html
<nav class="tabs" role="tablist" aria-label="Sections">
  <a href="#overview"     role="tab" data-tab="overview"     aria-selected="true"><span class="tab-mark">◈</span>Overview</a>
  <a href="#architecture" role="tab" data-tab="architecture" aria-selected="false"><span class="tab-mark">C1–C2</span>Architecture</a>
  <a href="#components"   role="tab" data-tab="components"   aria-selected="false"><span class="tab-mark">C3</span>Components</a>
  <a href="#platform"     role="tab" data-tab="platform"     aria-selected="false"><span class="tab-mark">C3·6</span>Platform</a>
  <a href="#delta"        role="tab" data-tab="delta"        aria-selected="false"><span class="tab-mark">Δ</span>Delta</a>
</nav>
```

Tabs are `<a href="#...">`, not `<button>` — they must be linkable and open in a new tab.

**Hash router** — required. Without it no plate and no delta row is addressable, and the
Delta tab cannot be cited from an issue. `TAB_OF` maps every in-document anchor to its
owning tab so a deep link opens the right panel *and* scrolls:

```js
(function () {
  var TAB_OF = {
    'c1': 'architecture', 'c2': 'architecture', 'd1': 'architecture',
    /* …one entry per plate id… */
  };
  for (var i = 1; i <= 40; i++) TAB_OF['d' + i] = 'delta';   // every delta row

  var tabs = document.querySelectorAll('.tabs a[data-tab]');
  var panels = document.querySelectorAll('.tab-panel');

  function show(name) {
    panels.forEach(function (p) { p.classList.toggle('is-active', p.id === 'tab-' + name); });
    tabs.forEach(function (t) { t.setAttribute('aria-selected', String(t.dataset.tab === name)); });
  }

  function route() {
    var h = decodeURIComponent(location.hash.replace('#', ''));
    var anchor = null, tab;
    if (h && document.getElementById('tab-' + h)) { tab = h; }
    else if (h && TAB_OF[h]) { tab = TAB_OF[h]; anchor = h; }
    else { tab = 'overview'; }
    show(tab);
    if (anchor) {
      requestAnimationFrame(function () {
        var el = document.getElementById(anchor);
        if (el) el.scrollIntoView({ block: 'start' });
      });
    } else { window.scrollTo(0, 0); }
  }

  window.addEventListener('hashchange', route);
  route();
})();
```

A click handler that only toggles classes and calls `scrollTo(0,0)` is the failure mode
this replaces — it looks identical in a browser and makes the whole document uncitable.

**TOC** — closes the Overview tab, one row per plate:

```css
.toc a { display: block; padding: 10px 12px; border-radius: 8px; text-decoration: none; }
.toc a:hover, .toc a:focus-visible { background: var(--accent-soft); }
.toc .t-num  { font-family: "IBM Plex Mono", monospace; font-size: 11px; color: var(--accent); }
.toc .t-name { font-size: .9rem; font-weight: 500; }
.toc .t-desc { font-size: .78rem; color: var(--ink-faint); display: block; margin-top: 2px; }
```

### Diagram rules

**Every plate MUST contain one inline `<svg viewBox>` and one `<figcaption>`. A plate
with no figure is incomplete.** A list of box names is not a diagram — if the boxes carry
no arrows, nothing has been said about the mechanism. This is the rule most likely to be
skipped under output pressure; skipping it makes the document a styled outline. When
running low on budget, cut plates, never figures: five plates with figures beat twelve
without.

- Depict the **mechanism**, not the name: the path a request takes, what enforces
  tenancy on each side.
- **Caption the negative space** — what is deliberately NOT an arrow is often the
  design's strongest claim.
- Label every arrow; one figure, one claim; `currentColor` + theme tokens.
- Colour is semantic, never decorative: wrap a `<g>` in `color: var(--planned)` and the
  strokes, fills and text inside inherit the build state through `currentColor`.

**The `<figcaption>` carries the argument, not a description.** One bold sentence stating
the claim, then the consequence that follows from it. If the caption could be deleted
without losing information, the figure was decoration:

```html
<figcaption>
  <b>No LLM sits on the request path.</b> Enrichment, entity resolution and scene
  detection are all called <em>offline</em> by the pipeline; the serving path reads only
  precomputed attributes — which is why the p50 budget holds even though every displayed
  attribute was produced by a model.
</figcaption>
```

### SVG skeleton — copy this

Inline SVG, no libraries, no external requests. `viewBox` width 940; height to fit.

```html
<figure>
  <div class="fig-scroll">
    <svg viewBox="0 0 940 470" role="img" aria-label="<one sentence describing the whole
         figure for a screen reader — actors, dependencies, and the direction of each edge>">
      <defs>
        <marker id="ar" viewBox="0 0 10 10" refX="9" refY="5"
                markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor"/>
        </marker>
      </defs>

      <text class="svg-band" x="20" y="26">PEOPLE</text>

      <!-- A node group: colour set once on the <g>, inherited via currentColor -->
      <g color="var(--ink)">
        <rect x="20" y="40" width="176" height="66" rx="4"
              fill="var(--surface-alt)" stroke="currentColor" stroke-width="1.2"/>
        <text class="svg-title" x="108" y="66" text-anchor="middle">Actor Name</text>
        <text class="svg-label" x="108" y="86" text-anchor="middle" opacity=".7">role description</text>
      </g>

      <!-- SPECIFIED / not-yet-built nodes: state colour + dashed stroke -->
      <g color="var(--planned)">
        <rect x="704" y="370" width="216" height="62" rx="4" fill="var(--planned-bg)"
              stroke="currentColor" stroke-width="1.4" stroke-dasharray="5 3"/>
        <text class="svg-title" x="812" y="394" text-anchor="middle">Planned Component</text>
      </g>

      <!-- Edges: every one labelled -->
      <g color="var(--ink-soft)">
        <line x1="348" y1="288" x2="348" y2="370"
              stroke="currentColor" stroke-width="1.3" marker-end="url(#ar)"/>
        <text class="svg-edge" x="354" y="332">SQL under RLS</text>
      </g>
    </svg>
  </div>
  <figcaption><b>The claim.</b> The consequence.</figcaption>
</figure>
```

Rules that make this render correctly:

- **`marker` ids must be unique per figure** (`ar`, `ar2`, `ar3`...). Duplicate ids across
  figures silently resolve to the first, and later arrowheads vanish.
- `role="img"` + a full-sentence `aria-label` on every `<svg>`. The label describes the
  *relationships*, not the shapes.
- Text classes are `.svg-title` (node names), `.svg-label` (node subtitles), `.svg-edge`
  (arrow labels), `.svg-band` (zone headers). They set `fill: currentColor` — never
  hardcode a hex in a diagram.
- The `.fig-scroll` wrapper plus `figure svg { min-width: 640px }` is what keeps a wide
  diagram scrollable on mobile instead of illegibly squashed.
- Dashed stroke = not built. Solid = built. Applied consistently, the reader sees build
  state without reading a single pill.

### Build-state vocabulary — applied to every box, row, and pill

`BUILT` (code exists, tested) · `BUILT, NOT WIRED` (code exists, not connected to
live data/server) · `SPECIFIED` (designed, not written) · `GAP / BACKLOG` (named, not
designed). Never mark an intention as a plan: SPECIFIED requires a spec to point at.

**These four are the only vocabulary permitted in a State column.** No prose states — not
"Built, no tests", not "Live on Vercel", not "Partially done". Prose states cannot be
counted, cannot be filtered, and quietly reintroduce the ambiguity the four-state
vocabulary exists to remove. Nuance goes in a separate `Note` column, never in the state.

Render every state as a pill, never as an ad-hoc styled span:

```html
<span class="pill p-built">BUILT</span>
<span class="pill p-partial">BUILT, NOT WIRED</span>
<span class="pill p-planned">SPECIFIED</span>
<span class="pill p-absent">GAP</span>
```

```css
.pill {
  display: inline-block; font-family: "IBM Plex Mono", ui-monospace, monospace;
  font-size: 10px; font-weight: 500; letter-spacing: .05em;
  padding: 4px 10px; border-radius: 100px; white-space: nowrap;
}
.p-built   { background: var(--built-bg);   color: var(--built); }
.p-partial { background: var(--partial-bg); color: var(--partial); }
.p-planned { background: var(--planned-bg); color: var(--planned); }
.p-absent  { background: var(--absent-bg);  color: var(--absent); }
```

State tokens (light; redefine each under the dark-section selector):

```css
--built: #1B7F5C;   --built-bg: #E2F1EA;
--partial: #A34509; --partial-bg: #FDE6D2;
--planned: #1B2F79; --planned-bg: #E4E9FB;
--absent: #77818E;  --absent-bg: #E9ECEF;
```

An inline `style="font-size:11px"` repeated at each tag site is the signal this rule was
skipped — one component, four modifiers, defined once.

### The Delta tab — the document's sync point

**The delta numbers come from `.claude/specs/roadmap.md`. Never mint your own.**

That registry owns every `D{n}` and `C{n}`; the Delta tab *renders* it. Read it, render its
rows in dependency order, and carry each row's state and "needs first" through unchanged.
If a plate needs a delta row that does not exist, add the row to the registry first — then
cite it.

This rule exists because the alternative already happened in a prior project (diskoe): the
design record and the component specs each minted `D1`-`D18` independently and agreed on
**none** of them, so no number in the repo was safe to cite from an issue.

If no registry file exists, create it before the Delta tab, seeded from the plates.


This tab is the seam to `/design-roadmap`, which files GitHub issues against it. If a
delta row cannot be linked to, the next stage has nothing mechanical to cite and falls
back to re-deriving the build queue by hand. **Addressability is the requirement**, not a
polish item.

- **Stable row IDs** (D1, D2, ...) that issues and plans cite; never renumber, only append.
- **"Needs first" column** — the dependency order that makes issue-filing mechanical.
- **Cross-links both ways** — every non-BUILT pill links to its D row; every D row links to the plate.
- **Decision register** — each unratified decision names what it blocks and who decides.
- **PRD coverage table** — every PRD § with its current state and evidence.

#### Required markup

Every delta row carries an `id`, and every non-BUILT state marker anywhere in the
document carries a link back to it:

```html
<!-- In the Delta tab -->
<tr id="d7">
  <td class="dnum">D7</td>
  <td>Server-side HITL tier derivation</td>
  <td><span class="pill p-planned">SPECIFIED</span></td>
  <td>D3</td>                                    <!-- Needs first -->
  <td><a href="#c3-component">C3 · Component</a></td>    <!-- back-link to the plate -->
  <td>EM</td>
</tr>

<!-- At every use site, in any tab -->
<span class="pill p-planned">SPECIFIED</span> <a class="dnum" href="#d7">D7</a>
```

Add `tr[id] { scroll-margin-top: 92px; }` so a deep link does not land under the sticky
tab bar.

#### PRD coverage table

Last section of the Delta tab. One row per PRD `§`, so a reviewer can confirm the design
covers the requirements without reading both documents side by side. An uncovered section
is a finding, not an omission — list it with `GAP` rather than leaving the row out:

```html
<tr>
  <td>§8</td>
  <td>Responsibility matrix</td>
  <td><span class="pill p-built">COVERED</span></td>
  <td><a href="#c2">C2 · Containers</a>, <a href="#arch-matrix">Architecture · matrix</a></td>
</tr>
```

Columns: PRD §, section name, coverage state, evidence (links to the plates that cover
it). Use the same four-state vocabulary, reading COVERED / PARTIAL / SPECIFIED / GAP.
