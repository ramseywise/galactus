# scripts/ — template-maintainer utilities

Tools for working on the template itself. Nothing here ships into rendered
projects (only `template/` is rendered).

| Script | What it does |
|---|---|
| `preview_defaults.py` | Prints what Copier itself resolves for `copier.yaml`'s questions under a given set of answers, without rendering: `make preview_defaults ARGS='project_type=rag'`, or `ARGS="--all"` to add the derived (`when: false`) values. The asked questions' values are checked against a real render by test; the derived values are Copier's but are not checked against a render. |
| `sync-global-skills.sh` | **RETIRED 2026-08-11 — refuses to run.** Global is no longer the skill reservoir; skills are owned by the repo that owns the stage (galactus = prototyping, guacamayo = production workflow, this template = scaffolding). The template payload and guacamayo have since diverged in *both* directions, so syncing either way would destroy real content. Re-source deliberately, per skill, by hand. Full rationale in the script's header. |

## Checking a scaffolded run

`make scaffold` records every file the template owns in the run's `.scaffold.lock`.
`make scaffold-verify RUN=<run dir>` (or `scaffold_verify.py --all <root>`) fails when a
`render` or support file changed, or when a Python `adapt` file changed outside its recorded
seams. Exit 1 names the files; exit 2 means it could not check. Nothing runs it for you on a
real run. In a session rooted in this repo, `.claude/hooks/scaffold_lock_guard.sh` also
refuses a Write or Edit to a `render` file or to the lock; it does not check `adapt` seams
and does not see Bash.
