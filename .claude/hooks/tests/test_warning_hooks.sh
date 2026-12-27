#!/usr/bin/env bash
# Shell test for the warn-only hooks docs_hygiene.sh and function_complexity_warning.sh.
#
# Each runs a Python check that exits 10 on a warning. Under `set -e` a bare exit 10
# used to end the hook before its status branch, so the warning was never logged and
# the hook itself exited 10. These cases pin: exit 0, and a log_event row for the file.
#
# Run: bash .claude/hooks/tests/test_warning_hooks.sh

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
BASH_BIN="$(command -v bash)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/warnhooks.XXXXXX")" && pwd -P)"
trap 'rm -rf "$T"' EXIT

PASSES=0
FAILS=0
check() {
  local name="$1" hook="$2" file="$3" want_ctx="$4"
  local telem="$T/telem-$PASSES-$FAILS" rc err=""
  mkdir -p "$telem"
  ( cd "$T" && env -i PATH="$PATH" HOME="$T" CLAUDE_TELEMETRY_DIR="$telem" \
      "$BASH_BIN" "$ROOT/.claude/hooks/$hook" \
      <<<"{\"tool_input\":{\"file_path\":\"$file\"}}" >/dev/null 2>"$T/err" )
  rc=$?
  [ "$rc" -eq 0 ] || err="$err [exit $rc, want 0]"
  grep -q "\"context\":\"$want_ctx" "$telem/.hook-log.jsonl" 2>/dev/null \
    || err="$err [no log row with context '$want_ctx']"
  if [ -z "$err" ]; then PASSES=$((PASSES + 1)); echo "PASS $name"
  else FAILS=$((FAILS + 1)); echo "FAIL $name:$err"; fi
}

mkdir -p "$T/docs" "$T/src"
printf '# Title\n\nline with trailing space \n' > "$T/docs/warn.md"
printf '# Title\n\nclean line\n' > "$T/docs/clean.md"
{
  printf 'def long_function():\n'
  for i in $(seq 1 45); do printf '    x%d = %d\n' "$i" "$i"; done
} > "$T/src/long.py"
printf 'def short():\n    return 1\n' > "$T/src/short.py"

check "docs_hygiene warning is logged, hook exits 0" docs_hygiene.sh "$T/docs/warn.md" "$T/docs/warn.md"
check "docs_hygiene clean file logs a pass" docs_hygiene.sh "$T/docs/clean.md" "pass: $T/docs/clean.md"
check "complexity warning is logged, hook exits 0" function_complexity_warning.sh "$T/src/long.py" "$T/src/long.py"
check "complexity clean file logs a pass" function_complexity_warning.sh "$T/src/short.py" "pass: $T/src/short.py"

# ---- missing helper: warning hooks fail open and say so --------------------------
# A PATH of symlinks to every tool the hooks need EXCEPT the one under test, so
# `command -v <tool>` fails. Asserts exit 0, exactly one stderr line containing
# "skipped", and a telemetry row "skipped: <tool>".
path_without() {  # path_without <tool>: prints a dir of symlinks lacking <tool>
  local skip="$1" d="$T/path-no-$1" t p
  mkdir -p "$d"
  for t in bash env dirname basename date head tr cat grep git mktemp rm mkdir stat wc tail sed cksum python3 jq; do
    [ "$t" = "$skip" ] && continue
    p="$(command -v "$t" 2>/dev/null)" || continue
    ln -sf "$p" "$d/$t"
  done
  echo "$d"
}
check_skip() {
  local name="$1" hook="$2" missing="$3" file="$4"
  local telem="$T/telem-skip-$PASSES-$FAILS" rc err="" lines
  mkdir -p "$telem"
  ( cd "$T" && env -i PATH="$(path_without "$missing")" HOME="$T" CLAUDE_TELEMETRY_DIR="$telem" \
      "$BASH_BIN" "$ROOT/.claude/hooks/$hook" \
      <<<"{\"tool_input\":{\"file_path\":\"$file\"}}" >/dev/null 2>"$T/err" )
  rc=$?
  [ "$rc" -eq 0 ] || err="$err [exit $rc, want 0]"
  lines=$(grep -c . "$T/err")
  [ "$lines" -eq 1 ] || err="$err [stderr has $lines lines, want 1]"
  grep -q "skipped, $missing not found" "$T/err" || err="$err [stderr lacks 'skipped, $missing not found']"
  grep -q "\"context\":\"skipped: $missing\"" "$telem/.hook-log.jsonl" 2>/dev/null \
    || err="$err [no log row 'skipped: $missing']"
  if [ -z "$err" ]; then PASSES=$((PASSES + 1)); echo "PASS $name"
  else FAILS=$((FAILS + 1)); echo "FAIL $name:$err"; fi
}
check_skip "docs_drift_warn skips without jq" docs_drift_warn.sh jq "$T/src/long.py"
check_skip "todo_write_nudge skips without jq" todo_write_nudge.sh jq "$T/src/long.py"
check_skip "docs_hygiene skips without jq" docs_hygiene.sh jq "$T/docs/warn.md"
check_skip "function_complexity_warning skips without jq" function_complexity_warning.sh jq "$T/src/long.py"
check_skip "docs_hygiene skips without python3" docs_hygiene.sh python3 "$T/docs/warn.md"
check_skip "function_complexity_warning skips without python3" function_complexity_warning.sh python3 "$T/src/long.py"

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
