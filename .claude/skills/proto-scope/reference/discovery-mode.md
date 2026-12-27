## Discovery mode

Folded in from `project-discovery`, 2026-08-14. Runs when the first word is `discovery`.

This is a **conversation, not a form**. The person may be a first-time volunteer who has
never built an AI system. The design interview above assumes vocabulary they may not have;
this mode does not.

### Tone contract — the reason this mode exists separately

- **Plain language.** Say "the AI finds answers in documents", not "RAG pipeline".
- **Concrete examples** from nonprofit contexts, not abstractions.
- **Choices as cards with trade-offs**, never open questions that require expertise to
  answer.
- **If they are unsure, narrow by asking what the demo should SHOW.** That question maps
  to an archetype more reliably than any amount of requirements talk.
- **Never make them feel there is a right answer they are missing.** There isn't one.

Violating the tone contract is the failure mode here — a discovery session that lapses
into design vocabulary produces confident answers to questions the person did not
understand, which is worse than no answers.

### Steps

**0 — Intake: who's in the room.** Two minutes, conversational. Role and background
(calibrates every later explanation); setup (OS, editor, languages, daily tools); team
working rules already agreed (review requirements, branch conventions, "never touch X").
The people named here seed the actor table in design mode.

**1 — Pain point elicitation.** Open with: *"Tell me about the nonprofit you're working
with. What's painful for them today — what takes too long, falls through cracks, or
frustrates people?"* Follow with *"can you give me a specific example — last week, what
happened?"*, *"who does this work today, and how long does it take?"*, *"what happens when
it goes wrong?"*

The goal is a concrete problem with a named actor and a real consequence. Not "they need
better data management" but *"their intake coordinator spends 3 hours per new client
looking up which programs they qualify for."*

**2 — Archetype matching.** Read `reference/archetype-selection.md`; present the 1–2 best
matches as cards (name, one sentence on what it does, one on why it fits, a concrete
similar project). If the pain point spans archetypes, name the primary — where the *hard
problem* lives — and note the secondary as a phase-2 add-on.

Then ask once: *"Does anyone talk to this out loud — a phone call, a live voice assistant —
where they'd expect to interrupt it mid-sentence?"* A yes makes the design realtime/duplex:
interrupt handling and a sub-second latency target are load-bearing, not polish. Push the
tier in step 3 up one and read `agent-voice.md` before scoping. A voice *interface* over a
request/response system — press to record, wait, get an answer — is not duplex and does not
carry that cost.

**3 — Complexity budget.** *"How much time and people do you have?"* Present three tiers
from `reference/archetype-selection.md`:

| Tier | Time | Team | What's realistic |
|------|------|------|-----------------|
| **Weekend sprint** | 1–2 days focused | 1–2 people | Working prototype, one happy path, no auth/deploy |
| **Multi-sprint** | 2–6 weeks | 2–4 people | Production-ready core feature, basic eval, deployed somewhere |
| **Semester** | 8–12 weeks | 3–6 people | Full system with auth, multi-tenancy, eval suite, handoff docs |

Then: *"are there hard deadlines — a demo day, a board presentation, a cohort end date?"*

**4 — Must-demonstrate items.** *"Imagine you're showing this to the nonprofit in 5
minutes. What do they need to see working to say 'yes, this is useful'?"* Push for 3–5
concrete items, reframing vague answers into demonstrable ones: "better data access" →
*"a volunteer types a question and gets the right regulation back in 3 seconds."*

**5 — Constraints and capacity**, then write the profile.

### Output

`.claude/docs/PROJECT-PROFILE.md` — intake, pain point, archetype (primary + any
secondary), complexity tier, must-demonstrate list, constraints. Lighter than `DESIGN.md`
and not a substitute for it.

**Next**: re-run `/proto-scope` without the keyword to turn the profile into `DESIGN.md`.

### Re-entry

If a profile already exists, skip what is answered and fill only what is blank. Same rule
as design mode.

---
