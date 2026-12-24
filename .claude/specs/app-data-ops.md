# App Data and Operations — Conventions

**Durable question:** How does state change safely (schema, jobs, releases, infrastructure), how do we get back when it goes wrong, and how do we say how far each of those has actually been checked?

*Distilled from refactoring two applications on 2026-11-17 (see Worked examples). For any design with a database, background work, or a host. `agent-runtime.md` covers where an agent's loop runs; this is the data and the deployment around it.*

---

## 1. Migrations

1. **Expand-only within a release.** A release adds nullable columns, tables, indexes and new code paths; it does not drop, rename or tighten what the previous release still reads. A drop or rename ships one release after the code stopped using the thing. There are no down-migrations. *Reason: rolling back the image must be safe against the upgraded schema, and that holds only if the schema only grew.*
2. **A checksum manifest pins every applied migration.** Each file's hash is stored when it is applied (or kept in a committed manifest), and a plain run and a status command fail when an applied file no longer matches. An applied migration is never edited; add a new one. *Reason: an edited migration means the repo and the database disagree about history, and nobody notices until a fresh database is built.*
3. **A check runs before the image swap**, on the image now serving: schema at a known revision, no half-applied migration, no revision the code does not know. A failed check stops the upgrade with nothing changed. *Reason: a database in a strange state is not something to upgrade over.*
4. **A new migration is run against a populated database before release**, not only from empty. Include the data fix the new constraint needs (close duplicates before building a unique index). *Reason: the empty-database path is the one that always passes.*
5. **Altering an existing object is drop-then-create.** `create ... if not exists` against a same-named object of a different kind skips silently and enforces nothing (`verification.md §5`). *Reason: the migration is recorded as applied and the invariant is not in force.*
6. **Databases that predate the tracking table are baselined deliberately** (a `--mark`-style command that records versions without running them), never by a default that re-applies the baseline. *Reason: the first run on an old database is the one that destroys data.*

## 2. Invariants and abandoned work

1. **Enforce an invariant in the database where the database can express it.** "One running job per graph" is a partial unique index (`unique (command) where status = 'running'`), and the application reports the violation as "already running", not as a 500. *Reason: a check-then-insert in application code has a race; an index does not.*
2. **Name each invariant, where it is enforced, and where it is only advisory.** A foreign key, a unique index, a check constraint, a not-null: say which invariants are constraints, and which are conventions the code keeps. *Reason: the second kind is the first to break.*
3. **Work that can be abandoned has a stated window and a closer.** A job row left `running` by a crashed process would block its key forever, so something closes rows older than a stated window as failed (before inserting the next, or at boot). The window is a named constant, matched to what the UI already calls "stuck", with a reason. *Reason: an invariant that can wedge without a way out is an outage on a timer.*
4. **Startup reconciles orphaned state loudly.** Anything left in flight by a dead process is failed with an error that says so, not left for clients to poll. *Reason: the state machine has to have an edge out of "running" that does not need the dead process.*
5. **The run log never stops a run**, except for the invariant itself: without the log table, the run goes on unrecorded and says so once; with the index, a second run is refused. *Reason: the record of work must not become a dependency of the work, but the guard must still guard.*
6. **A stateful write is idempotent or keyed**, so a retry after a timeout does not duplicate it. *Reason: every network write has an unknown outcome (`agent-reliability.md`).*

## 3. Backup, restore and shutdown

1. **No backup, no upgrade.** The upgrade command checks for a backup younger than a stated window (and takes one if absent); if it cannot, it exits non-zero and changes nothing. *Reason: the rollback for a bad migration is a restore, and a restore needs something to restore.*
2. **A restore drill is run and timed, and its result is recorded** with the date and the host. A backup that has never been restored is a hope. Until it has been run, the ledger (§6) says "not drilled". *Reason: the first restore must not be the one during an incident.*
3. **A restore goes to a new database, is checked, then swapped in**, with the old one kept until the check passes. *Reason: restoring over the only copy is how a restore becomes the incident.*
4. **Shutdown has a grace period at both layers, and the outer one is longer.** The application drains open requests within its own limit; the orchestrator's stop timeout (`stop_grace_period`, a termination grace) is set above it. *Reason: if the orchestrator's limit is shorter, it kills the process mid-drain and the grace period is decoration.*
5. **Jobs that outlive a request handle the stop signal**: finish or checkpoint the unit of work, release the lock row. *Reason: otherwise every deploy produces an abandoned run (§2.3).*

## 4. Releases

1. **A release is an immutable, tagged image**, referenced by tag (a commit-derived tag, never a moving `latest`), pulled, not built, on the host. *Reason: what runs is then exactly what CI built.*
2. **Rollback is to the previous tag**, and the previous tags are recorded on the host and kept from pruning (at least the last two). The upgrade command rolls back automatically when the new image does not become ready, and says loudly if the old one is not ready either. *Reason: rollback that depends on rebuilding is not a rollback.*
3. **Readiness gates the swap.** The upgrade waits for a readiness endpoint with a timeout that covers the image's start period. *Reason: "container started" is not "serving".*
4. **One operator entrypoint** with the same verbs on a laptop and on the host (start, stop, status, backup, restore, upgrade), with a dry-run mode that prints what it would do. *Reason: a procedure used only during incidents is a procedure nobody has practised.*
5. **Dependencies install from a lockfile with hashes.** Python: the lock's hashes with `--require-hashes` (or `uv sync --frozen`), and a separately hashed file for any wheel from a non-default index. Node: `npm ci` against the lockfile, exact versions in `package.json`. The image build never resolves new versions. *Reason: a swapped or newly published package must fail the build, not enter it.*
6. **Config for a second environment (staging) is a parameter of the same tooling**, not a copy of it, with its own volumes and env file. *Reason: a staging that differs in tooling cannot predict production.*

## 5. Infrastructure as code

1. **One small host or a few resources, written down in code**, in a folder that the template's infra skeleton (`template/infra/`) also follows. *Reason: infrastructure made by hand cannot be reviewed or rebuilt.*
2. **No SSH.** No inbound port 22; access is through the provider's session manager, with the instance role limited to that. *Reason: an open port and a key to rotate are the two most common ways in.*
3. **No secrets in state or in variables.** Application secrets live in the host's env file or secret files; user-data installs software and contains none. Encrypt volumes and the state bucket, block public access, require TLS. *Reason: state is readable by everyone who can plan.*
4. **CI validates and never applies.** Format check, init without a backend, validate; no credentials in CI, no plan, no apply. Apply is by hand, by the owner. *Reason: an apply from CI is a credential in CI that can change production.*
5. **Remote state is bootstrapped once, separately.** A small bootstrap module creates the state bucket and keeps its own local state (gitignored, kept by the owner); the main module's backend names neither bucket nor key in code and takes them at init, one key per environment. *Reason: the state bucket cannot be managed by the state it holds.*
6. **Choices that were not measured are labelled as such** in the infra README (instance size, volume size, cost), with the measurement that would settle them. *Reason: a chosen number reads as a measured one after a month.*

## 6. The status ledger

1. **Keep one page that says how far each capability has been checked**, in separate levels, never a single "done". Minimum levels: `built` (the code exists), `tested in CI` (a job exercises it and passed on the latest commit on the main branch), `checked on a host` (run on a real host, with date and host), `drilled` (backup and restore only: run from a real backup and timed). *Reason: a passing suite is not "deployed", and a pushed commit is not "qualified".*
2. **Each row names its evidence and what it does not cover.** *Reason: the second column is the one a reader acts on.*
3. **A level is claimed only on a re-run.** If CI has been red since a date, no row is `tested in CI` after that date, and the page says so. *Reason: `verification.md §9`, a status has an expiry.*
4. **Every ops doc and the infra README ends with a "Not verified" list**, one line each: the steps nobody has run on a host. An empty list means "nothing", not "not looked at". *Reason: the list is what keeps an unrun runbook from being read as a tested one.*
5. **A review's findings get a disposition table** (fixed, accepted with reason, not applicable) with the one check that would settle each, written by re-reading the code, not by copying the earlier status column. *Reason: the status column is the claim, and the claim is what decays.*

---

## Stack notes

**TypeScript (Next.js, Postgres).** SQL migrations as numbered files applied by a shell script that stores each file's sha256 in the migrations table and refuses an edited one; a status mode that changes nothing. Job state in a table with the partial unique index; the application maps the unique-violation code (`23505`, with the constraint name) to an `AlreadyRunning` error. Hosted platforms (serverless) change §3.4 and §4: the platform owns shutdown and image tags, so the rules become "database migration is a separate, gated step" and "promote and roll back by deployment id"; the rest holds.

**Python (FastAPI, Alembic or similar).** Alembic revisions with a committed manifest (`tests/db/migrations.sha256`) and a test that fails on a mismatch, plus a `db check` command the upgrade wrapper runs. The app runs `db upgrade` at start, after the upgrade script's backup gate. `stop_grace_period` in Compose above the server's own shutdown setting. `uv lock` hashes with `--require-hashes` in the image build.

**Mixed repo.** One migration tool owns the schema, and both sides read it; do not let each side migrate its own tables in a shared database. The release is one tag per deployable, and a release that changes the schema keeps both sides compatible with schema N and N+1 (§1.1). The ledger (§6) lists each side's rows separately, because the TypeScript side being tested in CI says nothing about the Python side.

## Worked examples

- librarian (`/Users/ramsey-wise/workspace/librarian`): `tests/db/migrations.sha256` and `librarian db check`; the `./librarian` wrapper (`upgrade`: db check, then backup gate, then pull, then readiness wait, then rollback to the previous tag; `restore`; dry-run mode); `docker-compose.yml` (`stop_grace_period`, with the app's own grace beside it); `Dockerfile` (hashed installs); `docs/ops/upgrade.md` (expand-only, rollback, Not verified), `docs/ops/restore.md` (drill table, empty); `infra/` (one host, no port 22, SSM, encrypted volume, `infra/bootstrap/` for remote state, `infra/README.md` with its Not verified list), `.github/workflows/ci.yml` (Terraform: format and validate only); `docs/status.md` (levels, evidence, not covered); `docs/security-review-2026-11-08.md` (disposition table).
- kiez (`/Users/ramsey-wise/workspace/kiez`): `db/migrate.sh` (checksums, `--status`, `--mark`); `db/migrations/0050_one_running_per_graph.sql` (partial unique index, with the data fix for existing duplicates); `web/pipeline/runs.ts` (`AlreadyRunningError`, abandoned runs closed after a stale window).
- Both are uncommitted working trees; cite paths, not commits. Neither has been applied to a host; librarian's status page says so.

## When this does not apply

- **A spike, or a prototype before `proto-harden`**: no manifest, no restore drill, no infra code. Keep state in one place you can delete, and say that is what it is.
- **A CLI-only tool with no persistent state**: §1 to §4 do not apply; §6 (say what was checked) still does.
- **A managed platform owns the layer** (managed database with point-in-time restore, a serverless host): §3 and §4 shift to what the platform provides; record what that is and what you did not verify about it.
- **Expand-only is not workable** (a destructive change that has to land at once): that is a design decision with a stated downtime or a maintenance window, recorded as one (`decision-record-shape.md`), not a quiet exception.
- **Single-user or throwaway data**: rules 3.2 and 3.3 may be reduced to "the data can be rebuilt from X", stated.

## Not verified

- Nothing here has been checked on a host: the worked examples' own status pages say no host is live and no restore has been run.
- The serverless variant in Stack notes is not drawn from a worked example.
- That the two-layer grace-period rule (§3.4) holds for orchestrators other than Compose.
