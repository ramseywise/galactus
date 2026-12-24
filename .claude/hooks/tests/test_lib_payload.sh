#!/usr/bin/env bash
# Shell test for lib.sh's payload readers, through the hooks that use them.
#
# claude_content used to read only .content / .new_string, so a MultiEdit payload
# (.tool_input.edits[].new_string) read as empty and secrets_scan passed it unread.
# claude_tool reads .tool_name from stdin; structure_guard read CLAUDE_TOOL_NAME,
# which Claude Code never sets.
#
# Run: bash .claude/hooks/tests/test_lib_payload.sh

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
BASH_BIN="$(command -v bash)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/libpayload.XXXXXX")" && pwd -P)"
trap 'rm -rf "$T"' EXIT

PASSES=0
FAILS=0
eq() {
  if [ "$2" = "$3" ]; then PASSES=$((PASSES + 1)); echo "PASS $1"
  else FAILS=$((FAILS + 1)); echo "FAIL $1: got '$2' want '$3'"; fi
}

# Source lib.sh with a payload on stdin and print one helper's output.
helper() {
  ( cd "$T" && env -i PATH="$PATH" HOME="$T" CLAUDE_TELEMETRY_DIR="$T" \
      "$BASH_BIN" -c "source '$ROOT/.claude/hooks/lib.sh'; $1" <<<"$2" )
}

eq "claude_content reads Write .content" \
  "$(helper claude_content '{"tool_input":{"content":"w"}}')" "w"
eq "claude_content reads Edit .new_string" \
  "$(helper claude_content '{"tool_input":{"new_string":"e"}}')" "e"
eq "claude_content joins MultiEdit edits[].new_string" \
  "$(helper claude_content '{"tool_input":{"edits":[{"new_string":"a"},{"new_string":"b"}]}}')" \
  "$(printf 'a\nb')"
eq "claude_content empty payload stays empty" \
  "$(helper claude_content '{"tool_input":{}}')" ""
eq "claude_tool reads .tool_name" \
  "$(helper claude_tool '{"tool_name":"MultiEdit","tool_input":{}}')" "MultiEdit"

# A secret added through MultiEdit is blocked (exit 2). Built at run time so this
# file holds no key-shaped literal.
fake_key="AKIA$(printf 'Z%.0s' $(seq 1 16))"
( cd "$T" && env -i PATH="$PATH" HOME="$T" CLAUDE_TELEMETRY_DIR="$T" \
    "$BASH_BIN" "$ROOT/.claude/hooks/secrets_scan.sh" \
    <<<"{\"tool_name\":\"MultiEdit\",\"tool_input\":{\"file_path\":\"$T/x.py\",\"edits\":[{\"old_string\":\"a\",\"new_string\":\"k = '$fake_key'\"}]}}" \
    >/dev/null 2>&1 )
eq "secrets_scan blocks a secret in a MultiEdit" "$?" "2"

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
