## DSSG platform context (loaded when DSSG detected in Step 0)

These are already decided for DSSG platform projects — do not re-decide them in the interview:

**Shared infrastructure** (neither project owns alone):

- Supabase Postgres — shared DB, `Business` / `Engagement` / `User` tables, RLS from day one
- Engagement lifecycle: `initial_meeting → budgeting → engagement_tracking → hackathon → membership_close`
- Platform API: shared auth check + engagement read/write (API key per calling service)
- Comms sender: triggered by `Engagement.stage` writes, plain transactional email (not n8n)

**Three actor roles** (all projects share these):

- **NPO Client** (external) — nonprofit partner, sees their own engagement status
- **Data Diplomat** (internal) — cohort volunteer, does the grassroots work with NGOs
- **DSSG core volunteer** (internal) — staff/leads, builds and runs the platform

**Per-project scope:**

_nonprofit-success-ai_ (customer portal):

- Actor: NPO Client (external-facing)
- Stage ownership: all stages EXCEPT `hackathon` (portal drives `initial_meeting` → `membership_close`)
- Handoff OUT: when `Engagement.stage` transitions to `hackathon`, project-mgmt-ai takes over
- Current state: React 19 + Firebase Auth + Firestore (no backend server)
- Open decision: Firebase vs. Supabase migration — resolve before adding AI features. If resolved toward
  Supabase, the concrete scaffold is `split_service` (Next.js + FastAPI + Supabase JWT, modeled on
  FOIA-Fluent).
- Multi-tenancy: non-negotiable (RLS required from day one)
- AI scope: to be defined — candidates: engagement summaries, stage suggestions, client chat

_project-mgmt-ai_ (lifecycle backend / coordination service):

- Actor: DSSG core volunteers + Data Diplomats (internal/volunteer-facing)
- Stage ownership: `hackathon` stage (receives handoff from portal)
- Handoff IN: `Engagement.stage === 'hackathon'` from nonprofit-success-ai
- Current state: README only — nothing built
- Scope risk: existing 8-sprint proposal is too broad; first task is MVP narrowing
- Auth: must reuse whatever nonprofit-success-ai lands on (one identity system)
- Key open question: which single slice ships first (meeting transcription? task extraction? handoff capture only?)

**For DSSG interview, focus on:**

1. Which project? (portal vs. lifecycle backend)
2. What's the AI doing in this project specifically? (not named in either repo yet)
3. MVP: what's the thinnest demo? (for portal: client sees their engagement status + one AI-generated summary; for lifecycle backend: hackathon handoff captured + team assigned)
4. Firebase vs. Supabase decision (blocks both projects)

---
