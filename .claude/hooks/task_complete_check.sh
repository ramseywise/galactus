#!/usr/bin/env bash
# Stop hook: blocks completion until lint passes on changed files and the tests
# nearest to them pass (see the Tests section for exactly which tests that is).
# Returns exit 2 (block) with feedback if issues found.
# Returns exit 0 (allow) if clean or no relevant changes.

set -euo pipefail
source "$(dirname "$0")/lib.sh" 2>/dev/null || true

# Vendored / reference trees: code the repo carries but does not own or build.
# A nested tree with its own pyproject.toml resolves ruff settings from THAT config,
# so a root-level exclude (even with force-exclude) cannot reach it — the only place
# to drop these is here, before ruff is invoked.
VENDOR_RE='^(examples|third_party|vendor)/|/(\.venv|venv|node_modules|site-packages)/'

# git prints paths relative to the repo root; run from there so they resolve when the
# session started in a subdirectory (before, every path failed the -f test and the
# hook logged "pass" having checked nothing).
top=$(git rev-parse --show-toplevel 2>/dev/null) && cd "$top"

# Changed files: tracked changes vs HEAD (staged + unstaged) plus untracked files not
# ignored, so a brand-new module is linted and tested too. Deleted files are skipped.
all_changed=$( { git diff --name-only HEAD 2>/dev/null; git ls-files -o --exclude-standard 2>/dev/null; } | sort -u || true)
changed_py=$(printf '%s\n' "$all_changed" | grep '\.py$' | grep -Ev "$VENDOR_RE" | while read -r f; do [ -f "$f" ] && echo "$f"; done || true)
changed_ts=$(printf '%s\n' "$all_changed" | grep -E '\.(ts|tsx)$' | grep -Ev "$VENDOR_RE" | while read -r f; do [ -f "$f" ] && echo "$f"; done || true)

# Scope warning (#93 item 7): warn, never block, when a changed file is named by no
# IN_PROGRESS plan's `**Files**` lines. Placed BEFORE the early exit below so a docs-only
# diff is checked too. The whole block is a subshell that starts with `set +euo pipefail`,
# initialises every variable it reads and guards every grep: this file runs under
# `set -euo pipefail`, so an unguarded no-match grep would abort the hook with exit 1
# before lint and tests ever ran (FA-001). It cannot change the parent's variables or
# exit status; its only output is one `systemMessage` JSON object on stdout.
# Plans are picked by `Status: IN_PROGRESS` in the working tree, whether or not they are
# in the diff (a diff-keyed pick goes silent once the mark is committed). A plan with no
# `**Files**` line is not in scope and not silent: it is named as `scope unchecked`.
(
  set +euo pipefail
  plans=""; covered=""; unchecked=""; outside=""; count=0; msg=""; pl=""; f=""; tok=""; hit=0
  plans=$(grep -lE '^Status:[[:space:]]*IN_PROGRESS' .claude/docs/plans/*.md 2>/dev/null || true)
  [ -n "$plans" ] || exit 0
  while IFS= read -r pl; do
    [ -n "$pl" ] || continue
    flines=$(grep -E '\*\*Files\*\*' "$pl" 2>/dev/null || true)
    if [ -z "$flines" ]; then
      unchecked="${unchecked:+$unchecked, }$(basename "$pl" .md)"
      continue
    fi
    toks=$(printf '%s\n' "$flines" | grep -o '`[^`]*`' 2>/dev/null | tr -d '`' || true)
    covered="${covered}${toks}"$'\n'
  done <<<"$plans"
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    case "$f" in .claude/docs/plans/*|.claude/docs/CHANGELOG.md) continue ;; esac
    hit=0
    while IFS= read -r tok; do
      [ -n "$tok" ] || continue
      case "$tok" in
        */) case "$f" in "$tok"*) hit=1; break ;; esac ;;
        *) if [ "$f" = "$tok" ]; then hit=1; break; fi ;;
      esac
    done <<<"$covered"
    if [ "$hit" -eq 0 ]; then
      count=$((count + 1))
      if [ "$count" -le 25 ]; then outside="${outside:+$outside, }$f"; fi
    fi
  done <<<"$all_changed"
  if [ "$count" -gt 25 ]; then outside="$outside, +$((count - 25)) more"; fi
  if [ "$count" -gt 0 ]; then
    msg="scope: $count changed files are not in any **Files** line of the IN_PROGRESS plans: $outside"
  fi
  if [ -n "$unchecked" ]; then
    msg="${msg:+$msg"$'\n'"}scope unchecked: $unchecked"
  fi
  if [ -n "$msg" ]; then jq -n --arg m "$msg" '{systemMessage:$m}' 2>/dev/null || true; fi
) || true

# Reviewed-diff warning (#92 step 8): warn, never block. A plan doc at `Status: EXECUTED`
# carries `Reviewed-diff: <sha256>` in its `## Review` body, recorded by /proto-review; when
# the tree hashes differently now, the code changed after the review. The function ends in
# `return 0` on every path and is called as `diff_review_warn || true`: this file runs under
# `set -euo pipefail`, and an uncaught `uv` failure would exit 1, which a Stop hook treats
# as non-blocking, skipping lint and tests entirely. A missing plan doc, a missing hash line,
# a failing `uv` and a non-matching grep all end in silence.
diff_review_warn() {
  local pl recorded now
  pl=""; recorded=""; now=""
  pl=$(grep -lE '^Status:[[:space:]]*EXECUTED' .claude/docs/plans/*.md 2>/dev/null | while read -r d; do grep -qE '^Reviewed-diff:[[:space:]]*[0-9a-f]+' "$d" 2>/dev/null && echo "$d"; done | head -1 || true)
  [ -n "$pl" ] || return 0
  recorded=$(grep -E '^Reviewed-diff:[[:space:]]*[0-9a-f]+' "$pl" 2>/dev/null | head -1 | sed -E 's/^Reviewed-diff:[[:space:]]*//' || true)
  [ -n "$recorded" ] || return 0
  now=$(uv run python -m review.cli diff-hash 2>/dev/null) || return 0
  [ -n "$now" ] || return 0
  if [ "$now" != "$recorded" ]; then
    echo "diff changed since review ($(basename "$pl" .md)): re-run /proto-review before committing" >&2
  fi
  return 0
}

# No code changes → nothing to check
if [ -z "$changed_py" ] && [ -z "$changed_ts" ]; then
  diff_review_warn || true
  exit 0
fi

errors=""

# NOTE (2026-07-19): ruff resolves settings from the config nearest each file.
# A repo whose ROOT has no ruff-readable config (no pyproject.toml / ruff.toml)
# gets ruff's BUILT-IN defaults — line-length 88, E+F rules — not the project's
# real settings, so this hook can report files that are correct under the config
# CI actually uses. That is a repo-config gap, not a hook bug: the fix is a root
# ruff.toml in the affected repo (done for ai-project-template, whose governing
# config is itself a Jinja template ruff cannot parse). Left resolved that way on
# purpose — having the hook guess at config, or skip checks when none is found,
# either misreports or silently disables the safety net.
# --- Python checks ---
if [ -n "$changed_py" ]; then
  # The project's own ruff (the version its lockfile pins) when its venv has one;
  # `uvx ruff` fetches whatever is latest, which can disagree with CI.
  if [ -x ".venv/bin/ruff" ]; then ruff_cmd=(.venv/bin/ruff); else ruff_cmd=(uvx ruff); fi
  # Lint (ruff check, no --fix — report only).
  # Branch on EXIT STATUS, not output emptiness: a clean run prints
  # "All checks passed!", which is non-empty and used to block every task that
  # touched a .py file. stderr is kept so a ruff crash surfaces as a failure
  # instead of being silently swallowed into "clean".
  # --force-exclude: ruff ignores a config's exclude list for paths passed
  # explicitly on the command line, which is exactly what this hook does. Without
  # it, a repo that excludes vendored/reference trees (examples/, third_party/)
  # still gets them linted here and blocks on code it does not own.
  set +e
  lint_output=$(printf '%s\n' "$changed_py" | tr '\n' '\0' | xargs -0 "${ruff_cmd[@]}" check --no-fix --force-exclude 2>&1)
  lint_status=$?
  set -e
  if [ $lint_status -ne 0 ]; then
    errors="${errors}LINT ERRORS (run ruff check --fix):\n${lint_output}\n\n"
  fi

  # Format check — same exit-status rule (ruff exits 1 when files need
  # reformatting), so this no longer depends on matching output wording.
  set +e
  format_output=$(printf '%s\n' "$changed_py" | tr '\n' '\0' | xargs -0 "${ruff_cmd[@]}" format --check --force-exclude 2>&1)
  format_status=$?
  set -e
  if [ $format_status -ne 0 ]; then
    errors="${errors}FORMAT ISSUES (run ruff format):\n${format_output}\n\n"
  fi
fi

# --- TypeScript checks ---
# Exit status decides, as for ruff above. The old form piped tsc into `head` behind
# `|| true` and blocked on any output at all, so a crash with no output passed and a
# clean run that printed a notice blocked.
# The project is the nearest ancestor directory of each changed file that holds a
# tsconfig.json (the repo root when none does): a TS project nested under runs/ has its own
# node_modules, so looking only at the repo root meant tsc never ran for it and the hook
# still read as passing (#61 friction item c). A project whose tsc is not installed is
# NOT VERIFIED (named, blocks once), never silently clean.
ts_unverified=""
if [ -n "$changed_ts" ]; then
  ts_projects=""
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    d=$(dirname "$f")
    while [ "$d" != "." ] && [ "$d" != "/" ] && [ ! -f "$d/tsconfig.json" ]; do d=$(dirname "$d"); done
    # No tsconfig.json anywhere above the file (e.g. template sources whose tsconfig is a
    # .jinja): check it at the root only when tsc is installed there (the pre-#61
    # behaviour); otherwise there is no project to check, so skip it rather than report
    # the root as "tsc not installed".
    if [ ! -f "$d/tsconfig.json" ] && [ ! -f "./node_modules/.bin/tsc" ]; then continue; fi
    ts_projects="${ts_projects}${d}"$'\n'
  done <<< "$changed_ts"
  ts_projects=$(printf '%s' "$ts_projects" | sort -u)
  while IFS= read -r proj; do
    [ -n "$proj" ] || continue
    if [ -f "$proj/node_modules/.bin/tsc" ]; then
      set +e
      tsc_output=$(cd "$proj" && npx tsc --noEmit 2>&1)
      tsc_status=$?
      set -e
      if [ $tsc_status -ne 0 ]; then
        errors="${errors}TYPESCRIPT ERRORS$([ "$proj" = "." ] || printf " in %s" "$proj") (tsc exit ${tsc_status}):\n$(printf '%s\n' "$tsc_output" | head -20)\n\n"
      fi
    else
      ts_unverified="${ts_unverified}  ${proj}: tsc not installed there (run npm ci); TypeScript not checked\n"
    fi
  done <<< "$ts_projects"
fi

# --- Tests ---
# Scope: for each changed .py file, the nearest ancestor directory that holds a
# `tests/` directory, up to the repo root. That is what this hook verifies and all it
# verifies: a changed file with no `tests/` above it runs nothing here, and the full
# suite is CI's job. Before 2026-12-23 only root `src/`, `core/` and `app/` triggered
# a run, so edits under `review/`, `runs/` or `experiments/` finished with no tests
# run while the hook still read as "lint + tests pass".
#
# Exit status decides, not output text. The old form ended in `| tail -10 || true`
# and grepped for FAILED|ERROR, so a run that could not start (uv missing, import
# error before collection, a usage error) printed neither word and passed.
#   0 → pass.  5 → no tests collected: not a failure, but logged, since zero tests
#   reads exactly like passing.  Anything else blocks, with the status shown.
#
# Time budget: all test runs together get TASK_CHECK_TEST_BUDGET seconds (default 300).
# A Stop hook that runs a ten-minute suite on every turn gets switched off, which
# verifies nothing. A suite that is cut off, or never started because the budget was
# spent, is NOT VERIFIED, which is neither a pass nor a failure: it blocks once, so
# the turn has to say which suites went unverified, and is let through on the retry
# (`stop_hook_active`), because blocking on it again would never end. Real failures
# block every time.
TEST_BUDGET="${TASK_CHECK_TEST_BUDGET:-300}"
unverified="$ts_unverified"

# run_with_budget <seconds> <outfile> <cmd...>: status of cmd, or 124 when cut off.
# Written out because macOS ships no `timeout`.
run_with_budget() {
  local secs="$1" out="$2" pid start
  shift 2
  "$@" >"$out" 2>&1 &
  pid=$!
  start=$SECONDS
  while kill -0 "$pid" 2>/dev/null; do
    if [ $((SECONDS - start)) -ge "$secs" ]; then
      pkill -P "$pid" 2>/dev/null
      kill "$pid" 2>/dev/null
      wait "$pid" 2>/dev/null
      return 124
    fi
    sleep 0.2
  done
  wait "$pid"
}

test_dirs=""
if [ -n "$changed_py" ] && [ -f "pyproject.toml" ] && grep -q "pytest" pyproject.toml 2>/dev/null; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    d=$(dirname "$f")
    while :; do
      # An unrendered template path (a `{{ ... }}` segment) holds the generated project's
      # test tree. Most of it imports packages that exist only after rendering and cannot
      # run in place, so the whole `tests/` dir is never picked. The exception is a
      # package with no template variables of its own: for a file in `<pkg>/` or in
      # `tests/unit/<pkg>/`, run `tests/unit/<pkg>` when it exists (this is how the
      # template's `ml` and `experiments` tests run). Otherwise keep walking up.
      # `evals` is excluded by name: its tests sit in `tests/unit/evals`, but the code
      # they import lives under `{{ eval_root }}/` and exists only after rendering, so
      # the directory fails at collection here whatever the change was.
      # A package whose code lives only under a templated dir (`spend`, `agents`: their
      # source is `{{ ai_source_root }}/<pkg>`) cannot import in place either, so the
      # directory runs only when `<pkg>/` sits beside `tests/` (as `ml/` does).
      # `core` is excluded by name too: its tests need the `indexed_db` fixture from
      # `tests/conftest.py.jinja` and a `data/raw_corpus` relative to the project root,
      # and both exist only after rendering, so the directory errors here as well.
      if [ -d "$d/tests" ] && [[ "$d" == *'{{'* ]]; then
        rest=${f#"$d"/}
        rest=${rest#tests/unit/}
        pkg=${rest%%/*}
        if [ "$pkg" != "$rest" ] && [[ "$pkg" != *'{{'* ]] && [ "$pkg" != "evals" ] && [ "$pkg" != "core" ] && [ -d "$d/$pkg" ] && [ -d "$d/tests/unit/$pkg" ]; then
          test_dirs="${test_dirs}${d}/tests/unit/${pkg}"$'\n'
          break
        fi
      elif [ -d "$d/tests" ]; then
        test_dirs="${test_dirs}${d}/tests"$'\n'
        break
      fi
      [ "$d" = "." ] && break
      d=$(dirname "$d")
    done
  done <<< "$changed_py"
  test_dirs=$(printf '%s' "$test_dirs" | sed 's|^\./||' | sort -u)
fi

if [ -n "$test_dirs" ]; then
  tests_started=$SECONDS
  test_out_file=$(mktemp "${TMPDIR:-/tmp}/tcc-out.XXXXXX")
  while IFS= read -r t; do
    [ -n "$t" ] || continue
    # Skip e2e tests that need running servers; prefer tests/unit/ where it exists
    if [ -d "$t/unit" ]; then
      pytest_args=("$t/unit")
    elif [ -d "$t/e2e" ]; then
      pytest_args=("$t" "--ignore=$t/e2e")
    else
      pytest_args=("$t")
    fi
    remaining=$((TEST_BUDGET - SECONDS + tests_started))
    if [ "$remaining" -le 0 ]; then
      unverified="${unverified}  ${t}: not started, the ${TEST_BUDGET}s budget was spent\n"
      continue
    fi
    set +e
    run_with_budget "$remaining" "$test_out_file" uv run pytest "${pytest_args[@]}" --tb=short -q --no-header -x
    test_status=$?
    set -e
    test_output=$(cat "$test_out_file" 2>/dev/null || true)
    case $test_status in
      124) unverified="${unverified}  ${t}: cut off after ${remaining}s\n" ;;
      0) ;;
      5) log_event "task_complete_check" 0 "no tests collected in ${t}" ;;
      1) errors="${errors}TEST FAILURES in ${t}:\n$(printf '%s\n' "$test_output" | tail -10)\n\n" ;;
      *) errors="${errors}TEST RUN DID NOT COMPLETE in ${t} (pytest exit ${test_status}):\n$(printf '%s\n' "$test_output" | tail -10)\n\n" ;;
    esac
  done <<< "$test_dirs"
  rm -f "$test_out_file"
fi

# --- Reviewed-diff warning (after the lint and test gate; warn only) ---
diff_review_warn || true

# --- Verdict ---
if [ -n "$errors" ]; then
  [ -n "$unverified" ] && errors="${errors}NOT VERIFIED (test budget ${TEST_BUDGET}s):\n${unverified}\n"
  log_event "task_complete_check" 2 "${errors:0:200}"
  printf '%b' "Task completion blocked — fix these before finishing:\n\n${errors}" >&2
  exit 2
fi

if [ -n "$unverified" ]; then
  # grep, not jq: if jq were missing this would read as "first attempt" forever.
  if printf '%s' "${_HOOK_INPUT:-}" | grep -Eq '"stop_hook_active"[[:space:]]*:[[:space:]]*true'; then
    log_event "task_complete_check" 0 "unverified, let through on retry: ${unverified:0:150}"
    exit 0
  fi
  log_event "task_complete_check" 2 "unverified: ${unverified:0:180}"
  printf '%b' "Lint passed, but these checks were NOT VERIFIED (test suites: within the ${TEST_BUDGET}s budget; TypeScript: tsc must be installed in the project):\n\n${unverified}\nNo failure was seen in them; none was ruled out either. Either run them yourself (uv run pytest <dir>, or npm run typecheck in the project) or tell the user plainly which suites were not run. Do not report them as passing. This check will not block a second time.\n" >&2
  exit 2
fi

log_event "task_complete_check" 0 "pass"
exit 0
