# Setup hygiene — CI repoint, global settings, stale cruft

Status: SUPERSEDED
Superseded-by: `2026-12-26-ci-repoint-hermetic-tests.md` (S1 for atlas and listen-wiseer, S4) and `2026-12-26-setup-hygiene-carried-decisions.md` (SC1-SC4, AT1-AT5, IR1-IR6)
Track: agent
Describes: partly (S2, S3 and part of S1 done; S4, S5 and the carried items open)
Date: 2026-10-30
Issue: #55

Sibling plans from the same audit: `2026-10-30-specs-canonical.md`,
`2026-10-30-global-guard-hooks.md`, `2026-10-30-review-engine-consolidation.md`.

## Research

Direct inspection of galactus, guacamayo, the product repos and `~/.claude/`, 2026-10-30.
Each item is small, reversible, and independent of the others.

| # | Finding | Evidence |
|---|---------|----------|
| R1 | Four repos' CI still calls the retiring template's reusable workflow | `uses: ramseywise/ai-project-template/.github/workflows/python-ci.yml@main` in `ci.yml` (and `dependabot-auto-merge.yml`) of atlas, librarian, listen-wiseer, guacamayo |
| R2 | The repoint is already written, never landed | `preserve/repoint-ci-to-galactus` exists in all four: atlas `d4a6101`, librarian `106831a`, listen-wiseer `310e49c`, guacamayo `e1b6176`. 1–3 one-line changes each. `galactus/.github/workflows/python-ci.yml` exists |
| R3 | Global default model is a stale pin | `~/.claude/settings.json` `"model": "claude-haiku-4-5-20251001"` |
| R4 | Global auto-mode context describes a parked project | `autoMode.environment` and two `soft_deny` rules describe DISKOE (`~/workspace/diskoe`), which now lives in `old/` |
| R5 | 17 unused third-party commands load into every session | `~/.claude/commands/*.agent.md` + `README.md`, all dated 2026-07-25, "AgenticOS (Under Construction)" |
| R6 | guacamayo's venv predates the machine move | test traceback paths read `/Users/wiseer/workspace/guacamayo/...` |
| R7 | One guacamayo test is not hermetic | `tests/telemetry/test_recurrence.py::test_live_corpus_directions_discriminate` reads the live findings corpus; fails on today's data (1 failed, 1158 passed) |
| R8 | guacamayo `AGENTS.md` is stale and duplicates CLAUDE.md | describes `review/` and `telemetry/` at the root (now `src/`) and per-dimension agent files (collapsed in GUA-158) |

Out of scope by decision (2026-10-30): guacamayo's plan docs stay untracked.

## Plan

Based on: direct codebase inspection (Research above).

Every step is staged only. Pushing branches and opening PRs is Ramsey's.

**S1. Land the CI repoint (R1, R2).** In each of atlas, librarian, listen-wiseer,
guacamayo: rebase `preserve/repoint-ci-to-galactus` onto current `main` and rename it to a
proper work branch. guacamayo is on `feat/portfolio-sweep-skill-ownership` with staged
work — do not switch its checkout; use a worktree. Ramsey pushes and opens the four PRs.
Order: galactus `python-ci.yml` must be on `origin/main` first (check with
`gh api repos/ramseywise/galactus/contents/.github/workflows/python-ci.yml`).
Verify: each PR's CI run goes green and its log shows the galactus workflow ref.
Then, and only then, ai-project-template can be archived.

**S2. Global settings (R3, R4).** In `~/.claude/settings.json`:
- `model` → the alias `"opus"` (an alias does not go stale the way a dated ID does).
- Drop the DISKOE `soft_deny` rules and the DISKOE-specific `environment` lines. Keep
  `$defaults`. Rewrite the environment block for this workspace: org `ramseywise`,
  galactus/guacamayo public, `.sounding/` and `.env*` sensitive, never commit or push.
- Back up first: `cp ~/.claude/settings.json ~/.claude/backups/settings.json.2026-10-30`.
Verify: `jq . ~/.claude/settings.json` parses; a fresh session reports the new model.

**S3. Archive the AgenticOS commands (R5).** `mv ~/.claude/commands ~/.claude/backups/commands-agenticos-2026-07`.
Reversible by moving back. Verify: a fresh session's skill list has no `*.agent` entries.

**S4. guacamayo venv + hermetic tests (R6, R7).** `rm -rf .venv && uv sync` in guacamayo.
Mark the live-corpus test with a `live` marker, register it in `pyproject.toml`, and
exclude it by default (`addopts = "-m 'not live'"`). Verify: `uv run pytest -q` → 0
failed; `uv run pytest -m live` still runs it on demand.

**S5. guacamayo AGENTS.md (R8).** Replace with a short pointer: what the repo is, then
"conventions live in CLAUDE.md". Keeps the file for non-Claude tools without a second
description to drift. Verify: `grep -c "review/driver.py" AGENTS.md` → 0.

### Verification

- S1: four green PR runs on the galactus workflow.
- S2: `jq -r .model ~/.claude/settings.json` → `opus`; `grep -c diskoe ~/.claude/settings.json` → 0.
- S3: `ls ~/.claude/commands` → no such directory.
- S4: guacamayo `uv run pytest -q` → `0 failed`.
- S5: AGENTS.md under 20 lines.

### Open Questions

- Q1: Default model. Plan says `opus`. Say if you want something else.
- Q2: Branch names for S1. No issues exist yet. Plan uses `bug/repoint-ci-to-galactus`
  unless you file issues first.

## Carried in on 2026-12-17

Checked against the repos on 2026-12-17. This is the one open plan for setup work.

**This plan's own steps.** S1 is done for guacamayo; atlas, listen-wiseer and librarian still need
their branches pushed and a green run each (Ramsey). S2 and S3 are done, except that the model reads
`opus[1m]`, not `opus`: confirm it is meant. S4 (guacamayo venv, `live` marker) and S5 (guacamayo
`AGENTS.md`) are not done. Branch naming for S1 (`bug/` or `chore/`) is open.

**From `2026-10-30-specs-canonical.md`** (S1, S2 and the galactus half of S5 done):

- SC1. `~/.claude/refs/agent-skills` is still a real directory, not a link.
- SC2. guacamayo `agent-safety.md` and `agent-uncertainty.md` are regular files. Decide: link, or copy
  plus a drift test.
- SC3. The refs-mirror target in guacamayo's `.sounding/refs` is not settled.
- SC4. guacamayo's `CLAUDE.md` row for the specs is unchecked.

**From `2026-10-28-absorb-ai-project-template.md`** (steps 0 to 5 done, PR #44; step 6 left):

- AT1. atlas's `copier update` / `_src_path` branch is unmerged.
- AT2. Archive ai-project-template on GitHub, after S1 is green everywhere (Ramsey).
- AT3. Triage that repo's open issues.
- AT4. guacamayo carries a stale `new-agent` fork.
- AT5. `stash@{0}` "experiments-vendoring" (20 files, GAL-39) needs a decision. Do not drop it unread.

**From `2026-11-07-claude-setup-intent-routing.md`** (S1 to S5 built):

- IR1. S6 measurement: a guacamayo `/track` row and five driven items, then keep or cut the build loop.
- IR2. D2 triage dispositions and the D3 scope decision.
- IR3. A2: check in a fresh session. A1: proof from a live run was not found.
- IR4. S2's after-figure was never recorded.
- IR5. Optional: `CLAUDE.md` is 9.7 KB against a goal of about 5 KB.
- IR6. `/fog` was removed in cd86b19 but is still named in `CLAUDE.md`, `pipeline.md`, `proto-refine`,
  `decide-shared` and the `fog-advisor` agent. Restore it or remove the pointers (Ramsey).

## Not verified

- Anything in guacamayo, atlas, listen-wiseer or librarian after 2026-12-17.
- Whether IR3's A1 ever ran live.
