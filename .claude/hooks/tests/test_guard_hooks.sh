#!/usr/bin/env bash
# Shell test for the three PreToolUse guards galactus registers on itself:
# pip_guard.sh and destructive_cmd_guard.sh (Bash), secrets_scan.sh (Write|Edit|MultiEdit).
#
# Each guard gets a block case (exit 2) and an allow case (exit 0), and the test checks
# that .claude/settings.json registers it under PreToolUse with that matcher. Until
# 2026-12-24 the scripts existed but none was registered, while CLAUDE.md said
# "Enforced by `pip_guard.sh`".
#
# Run: bash .claude/hooks/tests/test_guard_hooks.sh

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
HOOKS="$ROOT/.claude/hooks"
SETTINGS="$ROOT/.claude/settings.json"
BASH_BIN="$(command -v bash)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/guards.XXXXXX")" && pwd -P)"
trap 'rm -rf "$T"' EXIT

PASSES=0
FAILS=0
eq() {
  if [ "$2" = "$3" ]; then PASSES=$((PASSES + 1)); echo "PASS $1"
  else FAILS=$((FAILS + 1)); echo "FAIL $1: got '$2' want '$3'"; fi
}

# run_hook <script> <json payload>: prints the hook's exit status.
run_hook() {
  ( cd "$T" && env -i PATH="$PATH" HOME="$T" CLAUDE_TELEMETRY_DIR="$T" \
      "$BASH_BIN" "$HOOKS/$1" <<<"$2" >/dev/null 2>&1 )
  echo $?
}
bash_payload() { jq -cn --arg c "$1" '{tool_name:"Bash",tool_input:{command:$c}}'; }
write_payload() { jq -cn --arg c "$1" --arg f "$T/x.py" '{tool_name:"Write",tool_input:{file_path:$f,content:$c}}'; }

# ---- registration -----------------------------------------------------------
registered() {  # registered <matcher> <script>: "yes" when PreToolUse <matcher> runs <script>
  jq -r --arg m "$1" --arg s "$2" '
    [.hooks.PreToolUse[]? | select(.matcher == $m) | .hooks[].command | select(endswith("/.claude/hooks/" + $s))]
    | if length > 0 then "yes" else "no" end' "$SETTINGS"
}
eq "pip_guard registered on PreToolUse Bash" "$(registered Bash pip_guard.sh)" "yes"
eq "destructive_cmd_guard registered on PreToolUse Bash" "$(registered Bash destructive_cmd_guard.sh)" "yes"
eq "secrets_scan registered on PreToolUse Write|Edit|MultiEdit" "$(registered 'Write|Edit|MultiEdit' secrets_scan.sh)" "yes"

# ---- pip_guard --------------------------------------------------------------
eq "pip_guard blocks pip install" "$(run_hook pip_guard.sh "$(bash_payload 'pip install requests')")" "2"
eq "pip_guard allows uv add" "$(run_hook pip_guard.sh "$(bash_payload 'uv add requests')")" "0"

# ---- destructive_cmd_guard ---------------------------------------------------
eq "destructive_cmd_guard blocks rm -rf ~" "$(run_hook destructive_cmd_guard.sh "$(bash_payload 'rm -rf ~')")" "2"
eq "destructive_cmd_guard blocks git branch -D" "$(run_hook destructive_cmd_guard.sh "$(bash_payload 'git branch -D old ')")" "2"
eq "destructive_cmd_guard allows rm of a build dir" "$(run_hook destructive_cmd_guard.sh "$(bash_payload 'rm -rf build/')")" "0"
eq "destructive_cmd_guard allows a heredoc that only names rm -rf /" \
  "$(run_hook destructive_cmd_guard.sh "$(bash_payload "$(printf 'cat > notes.md <<EOF\nnever run rm -rf / here\nEOF')")")" "0"

# ---- secrets_scan -----------------------------------------------------------
# Built at run time so this file holds no key-shaped literal.
fake_key="AKIA$(printf 'Z%.0s' $(seq 1 16))"
eq "secrets_scan blocks an AWS key in a Write" "$(run_hook secrets_scan.sh "$(write_payload "k = '$fake_key'")")" "2"
eq "secrets_scan allows a settings lookup" "$(run_hook secrets_scan.sh "$(write_payload 'key = settings.api_key')")" "0"

# ---- jq missing: guards fail closed (contract 6) ----------------------------
# PATH of symlinks lacking jq. The block must be exit 2 AND carry the install-outside text.
NOJQ="$T/path-no-jq"
mkdir -p "$NOJQ"
for t in bash env dirname basename date head tr cat grep git mktemp rm mkdir wc tail sed cksum; do
  p="$(command -v "$t" 2>/dev/null)" && ln -sf "$p" "$NOJQ/$t"
done
nojq_case() {  # nojq_case <script>: checks exit 2 and the stderr text
  local rc err
  ( cd "$T" && env -i PATH="$NOJQ" HOME="$T" CLAUDE_TELEMETRY_DIR="$T" \
      "$BASH_BIN" "$HOOKS/$1" <<<'{"tool_input":{"command":"x","content":"y"}}' >/dev/null 2>"$T/nojq-err" )
  rc=$?
  eq "$1 exits 2 with jq missing" "$rc" "2"
  eq "$1 tells the user to install jq outside the session" \
    "$(grep -c 'Install jq outside this Claude session' "$T/nojq-err")" "1"
}
nojq_case secrets_scan.sh
nojq_case destructive_cmd_guard.sh
nojq_case pip_guard.sh

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
