# Personal targets (ship, pull, md-lint, ...) — optional, absent in CI.
-include ~/.claude/Makefile.common

.PHONY: help lint lint-render render-baseline render-diff test test-learning test-hooks scaffold scaffold-verify librarian-check new_project new_project_dev run_copier check_tools preview_defaults project

input_dir := .

help:  ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

lint:  ## Validate template paths, copier config, and Python lint
	@uv run python tools/template/validate_paths.py
	@ruff check tools/template/

## Lint the SCAFFOLD by rendering it and running the rendered project's own
## `make lint-check`. `make lint` above only covers tools/template/ — it cannot touch
## template/_scaffold/, whose files carry Jinja in both paths and bodies and so
## are unparseable by ruff until rendered. Without this target the scaffold's
## Python is linted exclusively by test-render.yml's "Lint rendered project"
## step, i.e. only after push (PR #65 shipped RUF046 + 6 unformatted files
## green locally on exactly this gap).
##
## Three profiles, chosen for lint COVERAGE rather than feature breadth:
##   defaults  the baseline scaffold surface
##   ml        adds {{ ml_source_root }} to the render's LINT_PATHS; with
##             include_ml=false the ML tree is rm -rf'd at render time, so it
##             is entirely lint-invisible without this row (this is the profile
##             PR #65 broke)
##   deep      adds ml/deep and its tests (optional_features deep_learning), which
##             the ml profile removes at render time; before this row only the
##             nightly ml-deep job in test-render.yml linted them, so a lint
##             error there merged green and failed on the schedule. Lint needs
##             the dev group only, so torch is never installed here
## Mirrors the CI step's install: lint needs the dev group (ruff) only, not the
## ~2GB agent runtime, hence `uv sync --only-group dev` + UV_NO_SYNC=1 to stop
## `uv run` re-syncing the full project underneath it.
##
## copier narrates 50+ _tasks to stderr; that is captured per-profile and only
## replayed when a render fails, so a passing run shows just the lint results.
##
## Usage: make lint-render                    (all profiles, temp dirs removed)
##        make lint-render KEEP=1             (leave the renders in place)
##        make lint-render PROFILES=ml        (one profile)
##        make lint-render DST=/some/path     (render root you choose, kept)
lint-render: check_tools
	@set -u; \
	failed=""; \
	for profile in $${PROFILES:-defaults ml deep}; do \
	  case "$$profile" in \
	    defaults) extra="" ;; \
	    ml) extra="-d include_ml=true" ;; \
	    deep) extra="-d include_ml=true -d optional_features=[dev_companion,deep_learning]" ;; \
	    *) echo "unknown profile: $$profile (valid: defaults ml deep)"; exit 2 ;; \
	  esac; \
	  if [ -n "$${DST:-}" ]; then dst="$$DST/$$profile"; keep=1; mkdir -p "$$dst"; \
	  else dst="$$(mktemp -d "$${TMPDIR:-/tmp}/ait_lint_$$profile.XXXXXX")" || exit 1; keep="$${KEEP:-}"; fi; \
	  log="$$dst.render.log"; \
	  echo "--- $$profile: rendering to $$dst"; \
	  if ! copier copy --overwrite --defaults --trust \
	    -d project_name=TestProject -d scaffold_full_project=true \
	    -d primary_backend_language=python -d primary_chat_agent=lg_agent \
	    -d include_agent_reference_library=false \
	    -d global_skills_source=none -d enable_macos_notifications=false \
	    $$extra $(input_dir) "$$dst" >"$$log" 2>&1; then \
	    echo "--- $$profile: render FAILED"; cat "$$log"; \
	    failed="$$failed $$profile(render)"; rm -f "$$log"; \
	    [ -n "$$keep" ] || rm -rf "$$dst"; continue; \
	  fi; \
	  rm -f "$$log"; \
	  if [ ! -f "$$dst/pyproject.toml" ]; then \
	    echo "--- $$profile: no pyproject.toml rendered — nothing to lint"; \
	    failed="$$failed $$profile(no-pyproject)"; \
	    [ -n "$$keep" ] || rm -rf "$$dst"; continue; \
	  fi; \
	  if ( cd "$$dst" && uv sync --only-group dev --quiet && UV_NO_SYNC=1 $(MAKE) lint-check ); then \
	    echo "--- $$profile: lint-check OK"; \
	  else \
	    echo "--- $$profile: lint-check FAILED"; failed="$$failed $$profile"; \
	  fi; \
	  if [ -n "$$keep" ]; then echo "--- $$profile: kept at $$dst"; else rm -rf "$$dst"; fi; \
	done; \
	if [ -n "$$failed" ]; then echo; echo "lint-render FAILED for:$$failed"; exit 1; fi; \
	echo; echo "lint-render passed"

## Did a tooling change disturb what the template renders? render-baseline saves one
## path+sha256 listing per RENDER_MATRIX profile; render-diff renders again and compares.
## Separate targets on purpose: a check must never compare a tree with a baseline it has
## just written. Save the baseline once, on a tree you trust, BEFORE the change.
## Usage: make render-baseline            (refuses to replace an existing baseline)
##        make render-baseline FORCE=1    (replace it)
##        make render-diff                (exit 1 and the differing paths on any change)
RENDER_BASELINE ?= .render-baseline
render-baseline:  ## Save the rendered-output baseline for all template profiles
	@uv run python tools/template/render_diff.py --save $(RENDER_BASELINE) $(if $(FORCE),--force,)

render-diff:  ## Re-render all template profiles and compare with the saved baseline
	@uv run python tools/template/render_diff.py --check $(RENDER_BASELINE)

test:  ## Validate paths + catalog check
	@uv run python tools/template/validate_paths.py
	@uv run python tools/template/validate_paths.py --catalog-check
	@uv run pytest tools/benchmark/tests -q

test-learning:  ## Pin google-adk / langgraph behaviour at the versions in versions.toml (real framework, no model, no network)
	@uv run --group learning pytest tests/learning -m learning -q

test-hooks:  ## Run the shell tests for .claude/hooks
	@failed=""; for t in .claude/hooks/tests/test_*.sh; do \
	  echo "== $$t"; out=$$(bash "$$t" 2>&1); rc=$$?; echo "$$out" | tail -1; \
	  if [ $$rc -ne 0 ]; then echo "$$out" | grep '^FAIL'; failed="$$failed $$t"; fi; \
	done; \
	if [ -n "$$failed" ]; then echo; echo "hook tests FAILED:$$failed"; exit 1; fi

## Copy the components a design.yaml names into a run directory (no model call).
## Refuses to replace a file that differs; see tools/template/scaffold_run.py.
## Usage: make scaffold DESIGN=path/to/design.yaml DEST=runs/ai/my-run
scaffold:  ## Scaffold a run from DESIGN=<design.yaml> into DEST=<dir>
	@if [ -z "$(DESIGN)" ] || [ -z "$(DEST)" ]; then \
	  echo "usage: make scaffold DESIGN=<design.yaml> DEST=<dir>"; exit 2; fi
	@uv run python tools/template/scaffold_run.py --design "$(DESIGN)" --dest "$(DEST)"

## Fails when a file the template owns has changed since `make scaffold`.
## See tools/template/scaffold_verify.py.
scaffold-verify:  ## Check one run against its .scaffold.lock: RUN=<dir>
	@test -n "$(RUN)" || { echo "usage: make scaffold-verify RUN=<run dir>" >&2; exit 2; }
	@uv run python tools/template/scaffold_verify.py "$(RUN)"

## .mcp.json launches Librarian from $LIBRARIAN_DIR, or from ../librarian (a sibling
## checkout) when that is unset. This resolves the same path from the repo root and
## checks the entry point starts, so a missing checkout is an error here instead of
## a server that quietly never connects.
librarian-check:  ## Check the Librarian checkout that .mcp.json will launch
	@dir="$${LIBRARIAN_DIR:-../librarian}"; \
	if [ ! -f "$$dir/pyproject.toml" ]; then \
	  echo "Librarian checkout not found at '$$dir'."; \
	  echo "Clone it beside this repo, or export LIBRARIAN_DIR=/absolute/path/to/librarian before starting Claude Code."; \
	  exit 1; fi; \
	uv run --directory "$$dir" librarian --help >/dev/null 2>&1 || { \
	  echo "Found '$$dir' but 'uv run librarian --help' failed there. Run 'uv sync' in it."; exit 1; }; \
	echo "Librarian OK: $$(cd "$$dir" && pwd)"

## Render the ML matrix entry to a real directory and run its pytest suite.
## validate_paths.py's run_render_tests() renders this same combination but only
## greps for unrendered Jinja before discarding the tree — the tests never run.
## Every ML step's Done-when command needs a rendered tree to run inside, so this
## target keeps the output and runs pytest in it.
## Usage: make test_render                 (renders to a temp dir, removes it after)
##        make test_render KEEP=1          (prints the path, leaves it in place)
##        make test_render DST=/some/path  (renders to a path you choose, keeps it)
##        make test_render PYTEST_ARGS="tests/unit/ml/test_transform.py -v"
##                                         (replaces the default pytest target)
test_render: check_tools
	@dst="$${DST:-$$(mktemp -d "$${TMPDIR:-/tmp}/ait_render.XXXXXX")}" && [ -n "$$dst" ] || exit 1; \
	keep="$${KEEP:-}"; [ -n "$${DST:-}" ] && keep=1; \
	echo "rendering to $$dst"; \
	copier copy --overwrite --defaults --trust \
	  -d project_name=TestProject -d scaffold_full_project=true \
	  -d primary_backend_language=python -d primary_chat_agent=lg_agent \
	  -d include_ml=true -d include_agent_reference_library=false \
	  -d global_skills_source=none -d enable_macos_notifications=false \
	  $(input_dir) "$$dst" >/dev/null || { echo "render FAILED"; rm -rf "$$dst"; exit 1; }; \
	( cd "$$dst" && uv sync --quiet && uv run pytest $${PYTEST_ARGS:-tests/unit/ml} ); \
	rc=$$?; \
	if [ -n "$$keep" ]; then echo "rendered tree kept at: $$dst"; else rm -rf "$$dst"; fi; \
	exit $$rc

check_tools:
	@command -v copier >/dev/null 2>&1 || { echo "copier not found — install with: uv tool install copier"; exit 1; }

## Apply this template into a new or existing project directory.
## Usage: make new_project output_dir="~/Workspace/my-project" project_name="My Project"
new_project: check_tools
	@$(MAKE) run_copier VCS_REF=""

## Same as new_project, but renders from the current dirty working tree
## instead of requiring a committed ref — useful while iterating on the template itself.
new_project_dev: check_tools
	@$(MAKE) run_copier VCS_REF="--vcs-ref HEAD"

run_copier:
	@output_dir=$${output_dir:-$$(read -p "output_dir (existing or new project path): " r && echo $$r)}; \
	project_name=$${project_name:-$$(read -p "project_name: " r && echo $$r)}; \
	mkdir -p "$$output_dir"; \
	output_dir=$$(cd "$$output_dir" && pwd); \
	copier copy $(VCS_REF) $(input_dir) "$$output_dir" --trust -d "project_name_input=$$project_name"

## Render a project from a genesis answers file produced by /new.
## Usage: make project ANSWERS=/tmp/genesis-answers.yml output_dir=~/workspace/my-project
##        make project ANSWERS=/tmp/genesis-answers.yml output_dir=~/workspace/my-project OVERWRITE=1
project: check_tools
	@answers=$${ANSWERS:-}; \
	if [ -z "$$answers" ]; then echo "ANSWERS is required — e.g. make project ANSWERS=/tmp/genesis-answers.yml output_dir=..."; exit 1; fi; \
	output_dir=$${output_dir:-$$(read -p "output_dir (target project path): " r && echo $$r)}; \
	mkdir -p "$$output_dir"; \
	output_dir=$$(cd "$$output_dir" && pwd); \
	overwrite_flag=$$([ -n "$${OVERWRITE}" ] && echo "--overwrite" || echo ""); \
	copier copy --vcs-ref HEAD --trust --defaults $$overwrite_flag --data-file "$$answers" $(input_dir) "$$output_dir"

## Preview resolved copier defaults without rendering any files.
## Usage: make preview_defaults ARGS='project_type=rag'
##        make preview_defaults ARGS='project_type=rag "external_systems=[slack,github]"'
##        make preview_defaults ARGS="--all"
## Overrides go through ARGS only: make reads a bare key=value as a make variable and
## would drop it, so that form is refused instead of run with defaults.
preview_defaults:
	@if [ -n "$(strip $(filter-out ARGS,$(foreach v,$(.VARIABLES),$(if $(filter command line,$(origin $(v))),$(v)))))" ]; then echo "preview_defaults: pass overrides as ARGS='key=value'" >&2; exit 2; fi
	@uv run python tools/template/preview_defaults.py $(ARGS)
