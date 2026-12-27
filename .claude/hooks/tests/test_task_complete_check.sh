#!/usr/bin/env bash
# Shell test for .claude/hooks/task_complete_check.sh (the Stop hook).
#
# Each case builds a throwaway git repo, changes files in it, and runs the real hook
# with stub `uv`, `uvx` and `npx` first on PATH. The stubs record their arguments and
# exit with a status the case chooses, so the test pins what the hook does with a
# runner's EXIT STATUS: no real pytest, ruff or tsc runs and nothing is downloaded.
# Telemetry goes to a temp directory; the real one is never written.
#
# Run: bash .claude/hooks/tests/test_task_complete_check.sh

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
HOOK="$ROOT/.claude/hooks/task_complete_check.sh"
BASH_BIN="$(command -v bash)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/tcc.XXXXXX")" && pwd -P)"
trap 'rm -rf "$T"' EXIT

PASSES=0
FAILS=0
CASE=""
CASE_ERR=""
begin() { CASE="$1"; CASE_ERR=""; }
eq() { [ "$1" = "$2" ] || CASE_ERR="$CASE_ERR [$3: got '$1' want '$2']"; }
has() { case "$1" in *"$2"*) ;; *) CASE_ERR="$CASE_ERR [$3: '$2' not in output]" ;; esac; }
hasnt() { case "$1" in *"$2"*) CASE_ERR="$CASE_ERR [$3: '$2' in output]" ;; esac; }
end_case() {
  if [ -z "$CASE_ERR" ]; then PASSES=$((PASSES + 1)); echo "PASS $CASE"
  else FAILS=$((FAILS + 1)); echo "FAIL $CASE:$CASE_ERR"; fi
}

# ---- stubs ------------------------------------------------------------------
# Each stub appends its argv to $STUB_LOG, prints $<NAME>_OUT and exits $<NAME>_RC.
BIN="$T/bin"; mkdir -p "$BIN"
mkstub() {
  local name="$1" upper
  upper=$(printf '%s' "$name" | tr '[:lower:]' '[:upper:]')
  cat > "$BIN/$name" <<EOF
#!/usr/bin/env bash
printf '%s %s\n' "$name" "\$*" >> "\$STUB_LOG"
[ -n "\${${upper}_SLEEP:-}" ] && sleep "\$${upper}_SLEEP"
[ -n "\${${upper}_OUT:-}" ] && printf '%s\n' "\$${upper}_OUT"
exit "\${${upper}_RC:-0}"
EOF
  chmod +x "$BIN/$name"
}
mkstub uv; mkstub uvx; mkstub npx

# ---- fixtures ---------------------------------------------------------------
N=0
REPO=""; STUB_LOG=""; RC=0; ERR=""; CALLS=""
UV_RC=0; UV_OUT=""; UVX_RC=0; UVX_OUT=""; NPX_RC=0; NPX_OUT=""; PATHV=""

# A fresh committed repo. Arguments are files to create and commit.
new_repo() {
  N=$((N + 1))
  REPO="$T/repo$N"; mkdir -p "$REPO"
  STUB_LOG="$T/calls$N"; : > "$STUB_LOG"
  UV_RC=0; UV_OUT=""; UVX_RC=0; UVX_OUT=""; NPX_RC=0; NPX_OUT=""
  UV_SLEEP=""; BUDGET=180; PAYLOAD=""
  PATHV="$BIN:$PATH"
  git -C "$REPO" init -q
  printf '[tool.pytest.ini_options]\n' > "$REPO/pyproject.toml"
  local f
  for f in "$@"; do
    mkdir -p "$REPO/$(dirname "$f")"
    printf 'x = 1\n' > "$REPO/$f"
  done
  git -C "$REPO" add -A
  git -C "$REPO" -c user.email=t@example.invalid -c user.name=t commit -q -m init
}

touch_file() { printf 'x = 2\n' > "$REPO/$1"; }

run() {
  ( cd "$REPO/${RUN_SUBDIR:-}" && env -i PATH="$PATHV" HOME="$T/home" CLAUDE_TELEMETRY_DIR="$T/telem" \
      STUB_LOG="$STUB_LOG" UV_RC="$UV_RC" UV_OUT="$UV_OUT" UVX_RC="$UVX_RC" \
      UVX_OUT="$UVX_OUT" NPX_RC="$NPX_RC" NPX_OUT="$NPX_OUT" UV_SLEEP="$UV_SLEEP" \
      TASK_CHECK_TEST_BUDGET="$BUDGET" \
      "$BASH_BIN" "$HOOK" <<<"$PAYLOAD" >"$T/out" 2>"$T/err" )
  RC=$?
  ERR="$(cat "$T/err")"
  CALLS="$(cat "$STUB_LOG")"
}
mkdir -p "$T/home" "$T/telem"

# ---- cases ------------------------------------------------------------------
begin "no code changes: allowed, nothing runs"
new_repo src/a.py tests/test_a.py
run
eq "$RC" 0 "exit"; eq "$CALLS" "" "runner calls"
end_case

begin "clean lint and passing tests: allowed"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$CALLS" "uv run pytest tests " "pytest target"
end_case

begin "pytest exit 1 blocks as a test failure"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
UV_RC=1; UV_OUT="assert 1 == 2"
run
eq "$RC" 2 "exit"; has "$ERR" "TEST FAILURES in tests" "label"; has "$ERR" "assert 1 == 2" "output shown"
end_case

# The old hook grepped output for FAILED|ERROR, so each of the next three passed.
begin "pytest fails without the words FAILED or ERROR: still blocks"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
UV_RC=1; UV_OUT="1 failed in 0.01s"
run
eq "$RC" 2 "exit"
end_case

begin "pytest usage or collection breakage (exit 2/4) blocks as did-not-complete"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
UV_RC=4; UV_OUT="no such option"
run
eq "$RC" 2 "exit"; has "$ERR" "TEST RUN DID NOT COMPLETE in tests (pytest exit 4)" "label"
end_case

begin "missing dependency: uv cannot start pytest (exit 127) blocks"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
UV_RC=127; UV_OUT="error: Failed to spawn: pytest"
run
eq "$RC" 2 "exit"; has "$ERR" "pytest exit 127" "status shown"
end_case

begin "uv itself not installed blocks rather than passing"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
rm "$BIN/uv"
# A PATH holding only the stubs plus the tools the hook needs, so a real uv on the
# machine cannot stand in for the missing one.
SAFE="$T/safebin"; mkdir -p "$SAFE"
for tool in git grep sed sort dirname head tail tr xargs cat date basename env printf mktemp rm sleep pkill; do
  p="$(command -v "$tool" 2>/dev/null)" && [ -x "$p" ] && ln -sf "$p" "$SAFE/$tool"
done
PATHV="$BIN:$SAFE"
run
eq "$RC" 2 "exit"; has "$ERR" "TEST RUN DID NOT COMPLETE" "label"
mkstub uv
end_case

begin "no tests collected (exit 5) does not block"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
UV_RC=5; UV_OUT="no tests ran"
run
eq "$RC" 0 "exit"
end_case

begin "absent test directory: no pytest run, allowed"
new_repo lib/a.py
touch_file lib/a.py
run
eq "$RC" 0 "exit"; hasnt "$CALLS" "pytest" "pytest call"
end_case

begin "no pytest in pyproject: no pytest run"
new_repo src/a.py tests/test_a.py
printf '[project]\nname = "x"\n' > "$REPO/pyproject.toml"
touch_file src/a.py
run
eq "$RC" 0 "exit"; hasnt "$CALLS" "pytest" "pytest call"
end_case

# Before 2026-12-23 only root src/, core/ and app/ triggered a test run.
begin "change outside src/core/app runs the nearest tests directory"
new_repo review/verdict.py review/tests/test_v.py tests/test_root.py
touch_file review/verdict.py
run
eq "$RC" 0 "exit"; has "$CALLS" "uv run pytest review/tests " "nearest tests"
hasnt "$CALLS" "uv run pytest tests " "root tests not run"
end_case

begin "nested source walks up to its run's tests, path with a space"
new_repo "runs/ml/customer segmentation/src/seg/fit.py" "runs/ml/customer segmentation/tests/test_fit.py"
touch_file "runs/ml/customer segmentation/src/seg/fit.py"
run
eq "$RC" 0 "exit"; has "$CALLS" "uv run pytest runs/ml/customer segmentation/tests " "target"
end_case

begin "a changed test file runs its own tests directory"
new_repo review/verdict.py review/tests/test_v.py
touch_file review/tests/test_v.py
run
has "$CALLS" "uv run pytest review/tests " "target"
end_case

begin "two changed areas: both run, one failure blocks"
new_repo review/a.py review/tests/test_a.py evals/b.py evals/tests/test_b.py
touch_file review/a.py; touch_file evals/b.py
UV_RC=1
run
eq "$RC" 2 "exit"; has "$CALLS" "pytest review/tests " "first"; has "$CALLS" "pytest evals/tests " "second"
end_case

begin "tests/unit preferred; tests/e2e ignored otherwise"
new_repo src/a.py tests/unit/test_a.py tests/e2e/test_e.py pkg/b.py pkg/tests/test_b.py pkg/tests/e2e/test_e.py
touch_file src/a.py; touch_file pkg/b.py
run
has "$CALLS" "uv run pytest tests/unit " "unit preferred"
has "$CALLS" "uv run pytest pkg/tests --ignore=pkg/tests/e2e " "e2e ignored"
end_case

begin "lint failure blocks on exit status"
new_repo src/a.py
touch_file src/a.py
UVX_RC=1; UVX_OUT="F401 unused import"
run
eq "$RC" 2 "exit"; has "$ERR" "LINT ERRORS" "label"
end_case

begin "tsc clean but chatty: allowed"
new_repo web/a.ts
mkdir -p "$REPO/node_modules/.bin"; : > "$REPO/node_modules/.bin/tsc"
printf 'export const x = 2\n' > "$REPO/web/a.ts"
NPX_RC=0; NPX_OUT="npm notice: new version available"
run
eq "$RC" 0 "exit"; has "$CALLS" "npx tsc --noEmit" "tsc ran"
end_case

begin "tsc fails with no output: blocks"
new_repo web/a.ts
mkdir -p "$REPO/node_modules/.bin"; : > "$REPO/node_modules/.bin/tsc"
printf 'export const x = 2\n' > "$REPO/web/a.ts"
NPX_RC=2; NPX_OUT=""
run
eq "$RC" 2 "exit"; has "$ERR" "TYPESCRIPT ERRORS (tsc exit 2)" "label"
end_case

# A TS project nested under runs/ has its own node_modules and tsconfig. The hook used to look
# for tsc at the repo root only, so a break inside such a project was never seen (#61).
begin "nested TS project: tsc runs in the project and its failure blocks"
new_repo runs/p/src/a.ts
printf '{}\n' > "$REPO/runs/p/tsconfig.json"
mkdir -p "$REPO/runs/p/node_modules/.bin"; : > "$REPO/runs/p/node_modules/.bin/tsc"
printf 'export const x = 2\n' > "$REPO/runs/p/src/a.ts"
NPX_RC=2; NPX_OUT="a.ts(1,1): error TS2322"
run
eq "$RC" 2 "exit"; has "$ERR" "TYPESCRIPT ERRORS in runs/p (tsc exit 2)" "label"; has "$CALLS" "npx tsc --noEmit" "tsc ran"
end_case

begin "nested TS project, tsc not installed there: NOT VERIFIED, named (never a silent pass)"
new_repo runs/p/src/a.ts
printf '{}\n' > "$REPO/runs/p/tsconfig.json"
printf 'export const x = 2\n' > "$REPO/runs/p/src/a.ts"
PAYLOAD='{"stop_hook_active": false}'
run
eq "$RC" 2 "exit"; has "$ERR" "NOT VERIFIED" "label"; has "$ERR" "runs/p: tsc not installed" "project named"
eq "$CALLS" "" "no runner called"
end_case

# A .ts file with no tsconfig.json above it and no tsc at the root (template sources, whose
# tsconfig is a .jinja) is not a project: it must not block as "tsc not installed" at ".".
begin "TS file with no tsconfig ancestor and no root tsc: skipped, not NOT VERIFIED"
new_repo template/web/a.ts
printf 'export const x = 2\n' > "$REPO/template/web/a.ts"
PAYLOAD='{"stop_hook_active": false}'
run
eq "$RC" 0 "exit"; hasnt "$ERR" "tsc not installed" "no misleading block"
eq "$CALLS" "" "no runner called"
end_case

begin "nested TS project, tsc not installed, retry: let through"
new_repo runs/p/src/a.ts
printf '{}\n' > "$REPO/runs/p/tsconfig.json"
printf 'export const x = 2\n' > "$REPO/runs/p/src/a.ts"
PAYLOAD='{"stop_hook_active": true}'
run
eq "$RC" 0 "exit"
end_case

# A slow suite is neither a pass nor a failure.
begin "suite cut off by the budget: blocks once as NOT VERIFIED, names it"
new_repo review/a.py review/tests/test_a.py
touch_file review/a.py
UV_SLEEP=5; BUDGET=1; PAYLOAD='{"stop_hook_active": false}'
run
eq "$RC" 2 "exit"; has "$ERR" "NOT VERIFIED" "label"; has "$ERR" "review/tests: cut off" "suite named"
hasnt "$ERR" "TEST FAILURES" "not called a failure"
end_case

begin "same cut-off on the retry (stop_hook_active): let through"
new_repo review/a.py review/tests/test_a.py
touch_file review/a.py
UV_SLEEP=5; BUDGET=1; PAYLOAD='{"stop_hook_active":true}'
run
eq "$RC" 0 "exit"
end_case

begin "budget spent by the first suite: the second is reported as not started"
new_repo evals/b.py evals/tests/test_b.py review/a.py review/tests/test_a.py
touch_file review/a.py; touch_file evals/b.py
UV_SLEEP=5; BUDGET=1
run
eq "$RC" 2 "exit"; has "$ERR" "evals/tests: cut off" "first"; has "$ERR" "review/tests: not started" "second"
end_case

begin "a real failure still blocks on the retry, with the unverified suite listed"
new_repo review/a.py review/tests/test_a.py
touch_file review/a.py
UVX_RC=1; UV_SLEEP=5; BUDGET=1; PAYLOAD='{"stop_hook_active":true}'
run
eq "$RC" 2 "exit"; has "$ERR" "LINT ERRORS" "failure"; has "$ERR" "NOT VERIFIED" "unverified listed"
end_case

begin "a file under an unrendered template path runs the root tests, not the template's"
new_repo "template/_scaffold/{{ py_root }}/ml/a.py" "template/_scaffold/{{ py_root }}/tests/unit/test_a.py" tests/unit/test_b.py
touch_file "template/_scaffold/{{ py_root }}/ml/a.py"
UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$CALLS" "uv run pytest tests/unit " "root tests run"; hasnt "$CALLS" "{{ py_root }}/tests" "template tests not run"
end_case

begin "a template package with its own unit tests runs those, not the whole template tree"
new_repo "template/_scaffold/{{ py_root }}/ml/a.py" "template/_scaffold/{{ py_root }}/tests/unit/ml/test_a.py" "template/_scaffold/{{ py_root }}/tests/unit/agents/test_c.py" tests/unit/test_b.py
touch_file "template/_scaffold/{{ py_root }}/ml/a.py"
UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$CALLS" "{{ py_root }}/tests/unit/ml" "package tests run"; hasnt "$CALLS" "tests/unit/agents" "other template tests not run"; hasnt "$CALLS" "{{ py_root }}/tests " "whole template tree not run"
end_case

begin "the template's evals tests are not run in place: their code exists only after rendering"
new_repo "template/_scaffold/{{ py_root }}/tests/unit/evals/test_m.py" "template/_scaffold/{{ py_root }}/tests/unit/ml/test_a.py" tests/unit/test_b.py
touch_file "template/_scaffold/{{ py_root }}/tests/unit/evals/test_m.py"
UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; hasnt "$CALLS" "uv run pytest template" "template evals tests not run"; has "$CALLS" "uv run pytest tests/unit " "root tests run"
end_case

begin "the template's core tests are not run in place: their fixture exists only after rendering"
new_repo "template/_scaffold/{{ py_root }}/core/pipelines/index.py" "template/_scaffold/{{ py_root }}/tests/unit/core/test_i.py" "template/_scaffold/{{ py_root }}/tests/unit/ml/test_a.py" tests/unit/test_b.py
touch_file "template/_scaffold/{{ py_root }}/core/pipelines/index.py"
UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; hasnt "$CALLS" "uv run pytest template" "template core tests not run"; has "$CALLS" "uv run pytest tests/unit " "root tests run"
end_case

begin "a template package whose code lives under a templated dir is not run in place"
new_repo "template/_scaffold/{{ py_root }}/{{ src }}/spend/a.py" "template/_scaffold/{{ py_root }}/tests/unit/spend/test_s.py" "template/_scaffold/{{ py_root }}/tests/unit/ml/test_a.py" tests/unit/test_b.py
touch_file "template/_scaffold/{{ py_root }}/tests/unit/spend/test_s.py"
UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; hasnt "$CALLS" "uv run pytest template" "templated-source package tests not run"; has "$CALLS" "uv run pytest tests/unit " "root tests run"
end_case

begin "an untracked new .py file is linted and its tests run"
new_repo src/a.py tests/test_a.py
printf 'x = 3\n' > "$REPO/src/new_mod.py"
UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$CALLS" "src/new_mod.py" "new file linted"; has "$CALLS" "uv run pytest tests " "pytest target"
end_case

begin "an ignored untracked .py file is not picked up"
new_repo src/a.py tests/test_a.py
printf 'build/\n' > "$REPO/.gitignore"
mkdir -p "$REPO/build"; printf 'x = 3\n' > "$REPO/build/gen.py"
run
eq "$RC" 0 "exit"; hasnt "$CALLS" "build/gen.py" "ignored file"
end_case

begin "a session started in a subdirectory still checks the changed file"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
RUN_SUBDIR=src; UVX_RC=1; UVX_OUT="E999 bad"
run
RUN_SUBDIR=""
eq "$RC" 2 "exit"; has "$CALLS" "src/a.py" "file linted"; has "$ERR" "LINT ERRORS" "blocked"
end_case

begin "a project venv's pinned ruff is used instead of uvx"
new_repo src/a.py
touch_file src/a.py
mkdir -p "$REPO/.venv/bin"
printf '#!/usr/bin/env bash\nprintf "venv-ruff %%s\\n" "$*" >> "%s"\nexit 0\n' "$STUB_LOG" > "$REPO/.venv/bin/ruff"
chmod +x "$REPO/.venv/bin/ruff"
run
eq "$RC" 0 "exit"; has "$CALLS" "venv-ruff check" "venv ruff lints"; hasnt "$CALLS" "uvx" "uvx not used"
end_case

# ---- scope warning (#93 item 7): warn when a change is in no IN_PROGRESS plan's Files ----
# plan_doc <name> <status> [<Files-line>]: write a plan doc in the throwaway repo.
plan_doc() {
  mkdir -p "$REPO/.claude/docs/plans"
  { printf 'Status: %s\n\n## Steps\n' "$2"; [ -n "${3:-}" ] && printf '#### Step 1: x\n**Files**: %s\n' "$3"; } > "$REPO/.claude/docs/plans/$1.md"
}
commit_all() { git -C "$REPO" add -A; git -C "$REPO" -c user.email=t@example.invalid -c user.name=t commit -q -m more; }
OUTV() { cat "$T/out"; }

begin "scope: an in-scope edit gives no message"
new_repo src/a.py tests/test_a.py
plan_doc p1 IN_PROGRESS '`src/a.py`'
commit_all
touch_file src/a.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; eq "$(OUTV)" "" "stdout"
end_case

begin "scope: one out-of-scope file is named, exit code unchanged"
new_repo src/a.py src/b.py tests/test_a.py
plan_doc p1 IN_PROGRESS '`src/a.py`'
commit_all
touch_file src/a.py; touch_file src/b.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$(OUTV)" "systemMessage" "message"; has "$(OUTV)" "src/b.py" "names the file"; hasnt "$(OUTV)" "src/a.py" "in-scope file not named"
jq -e . "$T/out" >/dev/null 2>&1 || CASE_ERR="$CASE_ERR [stdout is not valid JSON]"
end_case

begin "scope: no IN_PROGRESS plan in the tree is silent"
new_repo src/a.py tests/test_a.py
plan_doc p1 READY '`src/other.py`'
commit_all
touch_file src/a.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; eq "$(OUTV)" "" "stdout"
end_case

begin "scope: an IN_PROGRESS plan already committed (not in the diff) still warns"
new_repo src/a.py src/b.py tests/test_a.py
plan_doc p1 IN_PROGRESS '`src/a.py`'
commit_all
touch_file src/b.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$(OUTV)" "src/b.py" "names the file"
end_case

begin "scope: two IN_PROGRESS plans give the union of their Files"
new_repo src/a.py src/b.py src/c.py tests/test_a.py
plan_doc p1 IN_PROGRESS '`src/a.py`'
plan_doc p2 IN_PROGRESS '`src/b.py`'
commit_all
touch_file src/a.py; touch_file src/b.py; touch_file src/c.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$(OUTV)" "src/c.py" "names the uncovered file"; hasnt "$(OUTV)" "src/a.py" "a covered"; hasnt "$(OUTV)" "src/b.py" "b covered"
end_case

begin "scope: a trailing-slash Files entry is a prefix"
new_repo src/a.py src/sub/b.py tests/test_a.py
plan_doc p1 IN_PROGRESS '`src/sub/`'
commit_all
touch_file src/sub/b.py; touch_file src/a.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$(OUTV)" "src/a.py" "outside the prefix is named"; hasnt "$(OUTV)" "src/sub/b.py" "inside the prefix is covered"
end_case

begin "scope: a docs-only diff with an out-of-scope file still warns"
new_repo src/a.py README.md
plan_doc p1 IN_PROGRESS '`src/a.py`'
commit_all
printf 'changed\n' > "$REPO/README.md"
run
eq "$RC" 0 "exit"; has "$(OUTV)" "README.md" "names the docs file"; eq "$CALLS" "" "no runner calls (no code changed)"
end_case

begin "scope: a plan with no Files lines is named as unchecked, no error"
new_repo src/a.py tests/test_a.py
plan_doc nofiles IN_PROGRESS
commit_all
touch_file src/a.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$(OUTV)" "scope unchecked: nofiles" "unchecked line"
end_case

begin "scope: a file named a\"b\\c.py yields valid JSON"
new_repo src/a.py
plan_doc p1 IN_PROGRESS '`src/a.py`'
commit_all
printf 'x = 1\n' > "$REPO"'/a"b\c.py'
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; jq -e .systemMessage "$T/out" >/dev/null 2>&1 || CASE_ERR="$CASE_ERR [stdout is not valid JSON with a systemMessage]"
end_case

begin "scope (FA-001): an IN_PROGRESS plan with no Files lines plus a ruff error still exits 2 with the feedback"
new_repo src/a.py tests/test_a.py
plan_doc nofiles IN_PROGRESS
commit_all
touch_file src/a.py
UVX_RC=1; UVX_OUT="E999 bad"
run
eq "$RC" 2 "exit"; has "$ERR" "LINT ERRORS" "lint feedback survives the scope block"; has "$(OUTV)" "scope unchecked" "scope message also printed"
end_case

begin "scope (FA-001): an out-of-scope file plus a clean run does not change the exit code (set -u path)"
new_repo src/a.py src/b.py tests/test_a.py
plan_doc p1 IN_PROGRESS '`src/a.py`'
commit_all
touch_file src/b.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; hasnt "$ERR" "unbound" "no unset-variable error"
end_case

# ---- reviewed-diff warning (#92 step 8) --------------------------------------
# `uv run python -m review.cli diff-hash` is answered by the real, stdlib-only
# review/diffhash.py (loaded by path, so no venv is needed); every other uv call keeps the
# stub behaviour. A failing uv (UV_RC != 0) fails the diff-hash call too.
DH_PY='import importlib.util as u,sys; s=u.spec_from_file_location("dh",sys.argv[1]); m=u.module_from_spec(s); s.loader.exec_module(m); print(m.diff_hash(sys.argv[2]))'
cat > "$BIN/uv" <<UVSTUB
#!/usr/bin/env bash
printf 'uv %s\n' "\$*" >> "\$STUB_LOG"
if [ "\${UV_RC:-0}" != "0" ]; then
  [ -n "\${UV_OUT:-}" ] && printf '%s\n' "\$UV_OUT"
  exit "\$UV_RC"
fi
case "\$*" in
  *diff-hash*) exec python3 -c '$DH_PY' "$ROOT/review/diffhash.py" "\$PWD" ;;
esac
[ -n "\${UV_OUT:-}" ] && printf '%s\n' "\$UV_OUT"
exit 0
UVSTUB
chmod +x "$BIN/uv"

# executed_doc <name> <hash>: an EXECUTED plan doc whose ## Review body records <hash>.
executed_doc() {
  mkdir -p "$REPO/.claude/docs/plans"
  { printf 'Status: EXECUTED\nReview: pending\n\n## Review\n'; [ -n "${2:-}" ] && printf 'Reviewed-diff: %s\n' "$2"; printf 'ok\n'; } > "$REPO/.claude/docs/plans/$1.md"
}
real_hash() { python3 -c "$DH_PY" "$ROOT/review/diffhash.py" "$REPO"; }
ignore_docs() { printf '.claude/docs/\n' > "$REPO/.gitignore"; }

begin "review-diff: unchanged tree since review prints no warning, exit unchanged"
new_repo src/a.py tests/test_a.py
ignore_docs
touch_file src/a.py
executed_doc p1 "$(real_hash)"
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; hasnt "$ERR" "diff changed since review" "no warning"
end_case

begin "review-diff: an edit after the recorded hash warns, exit unchanged"
new_repo src/a.py tests/test_a.py
ignore_docs
touch_file src/a.py
executed_doc p1 "$(real_hash)"
printf 'x = 3\n' > "$REPO/src/a.py"
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$ERR" "diff changed since review" "warning"
end_case

begin "review-diff: an edit to an untracked file after the recorded hash warns"
new_repo src/a.py tests/test_a.py
ignore_docs
printf 'y = 1\n' > "$REPO/src/new.py"
executed_doc p1 "$(real_hash)"
printf 'y = 2\n' > "$REPO/src/new.py"
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; has "$ERR" "diff changed since review" "warning"
end_case

begin "review-diff: no EXECUTED plan doc prints nothing"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; hasnt "$ERR" "diff changed" "silent"
end_case

begin "review-diff: EXECUTED plan with no Reviewed-diff line prints nothing"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
executed_doc p1 ""
UVX_OUT="All checks passed!"; UV_OUT="1 passed"
run
eq "$RC" 0 "exit"; hasnt "$ERR" "diff changed" "silent"
end_case

begin "review-diff (P-F5): uv failing plus a ruff error still exits 2 with the ruff feedback"
new_repo src/a.py tests/test_a.py
touch_file src/a.py
executed_doc p1 "deadbeef"
UV_RC=1; UV_OUT="boom"; UVX_RC=1; UVX_OUT="E999 bad"
run
eq "$RC" 2 "exit"; has "$ERR" "LINT ERRORS" "ruff feedback"; hasnt "$ERR" "diff changed" "no warning from a failed hash"
end_case

begin "review-diff (P-F5): uv failing on a docs-only diff exits 0, silent"
new_repo src/a.py README.md
executed_doc p1 "deadbeef"
printf 'changed\n' > "$REPO/README.md"
UV_RC=1
run
eq "$RC" 0 "exit"; hasnt "$ERR" "diff changed" "silent"
end_case

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
