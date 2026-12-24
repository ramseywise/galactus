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

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
