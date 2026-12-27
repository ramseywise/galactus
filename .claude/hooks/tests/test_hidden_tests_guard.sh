#!/usr/bin/env bash
# Shell test for .claude/hooks/hidden_tests_guard.sh (the benchmark tripwire).
#
# Every case feeds a synthetic payload through the hook's real stdin (a pipe) with
# CLAUDE_TOOL_INPUT unset, so a hook that re-reads stdin after lib.sh fails the allow
# and deny cases alike. Each run uses a temp HOME and a temp telemetry directory; the
# real telemetry directory is never written. No model is called and no real hidden
# directory is read: every "hidden" directory here is an empty temp fixture.
#
# Run: bash .claude/hooks/tests/test_hidden_tests_guard.sh

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
HOOK_REAL="$ROOT/.claude/hooks/hidden_tests_guard.sh"
SETTINGS="$ROOT/.claude/settings.json"
BASH_BIN="$(command -v bash)"
JQ_BIN="$(command -v jq)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/htg.XXXXXX")" && pwd -P)"
trap 'chmod -R u+w "$T" 2>/dev/null; rm -rf "$T"' EXIT

PASSES=0
FAILS=0
SKIPS=0
CASE=""
CASE_ERR=""
begin() { CASE="$1"; CASE_ERR=""; SKIPPED=""; }
skip_case() { SKIPPED="$1"; }
eq() { [ "$1" = "$2" ] || CASE_ERR="$CASE_ERR [$3: got '$1' want '$2']"; }
end_case() {
  if [ -n "$SKIPPED" ]; then SKIPS=$((SKIPS + 1)); echo "SKIP $CASE: $SKIPPED"
  elif [ -z "$CASE_ERR" ]; then PASSES=$((PASSES + 1)); echo "PASS $CASE"
  else FAILS=$((FAILS + 1)); echo "FAIL $CASE:$CASE_ERR"; fi
}

# ---- fixtures ---------------------------------------------------------------
HOME_T="$T/home"; mkdir -p "$HOME_T"
HIDDEN="$T/h/deep/hidden"; mkdir -p "$HIDDEN"
SIBLING="$T/h/deep/hidden-sibling"; mkdir -p "$SIBLING"
LINK="$T/link"; ln -s "$HIDDEN" "$LINK"
PROJ="$T/proj/a/b"; mkdir -p "$PROJ"
PROJLINK="$T/projlink"; ln -s "$PROJ" "$PROJLINK"
OTHER="$T/other/dir"; mkdir -p "$OTHER"
REGFILE="$T/afile"; : > "$REGFILE"
META="$T/h2/a.b+c"; mkdir -p "$META"
mkdir -p "$T/telem"

HID=""; TELEM=""; TELEMV=""; PROJV=""; PATHV=""; HOOKP=""; SID="sess-1"
RC=0; ERR=""; LOG=""; TN=0

reset() {
  TN=$((TN + 1))
  TELEM="$T/telem/$TN"; mkdir -p "$TELEM"
  TELEMV="$TELEM"; HID="$HIDDEN"; PROJV="$PROJ"; PATHV="$PATH"
  HOOKP="$HOOK_REAL"; SID="sess-1"
  LOG="$TELEM/.hidden-guard-checked.jsonl"
}

# Payload builders (synthetic only).
pb() { "$JQ_BIN" -nc --arg t Bash --arg s "$SID" --arg c "$1" \
  '{tool_name:$t,session_id:$s,tool_input:{command:$c}}'; }
pf() { "$JQ_BIN" -nc --arg t "$1" --arg s "$SID" --arg k "$2" --arg v "$3" \
  '{tool_name:$t,session_id:$s,tool_input:{($k):$v}}'; }

# Run the hook with the globals above. The payload goes through a pipe.
run() {
  local -a e
  e=(PATH="$PATHV" HOME="$HOME_T")
  [ "$HID" != "__UNSET__" ] && e+=(GALACTUS_BENCH_HIDDEN="$HID")
  [ "$TELEMV" != "__UNSET__" ] && e+=(CLAUDE_TELEMETRY_DIR="$TELEMV")
  [ "$PROJV" != "__UNSET__" ] && e+=(CLAUDE_PROJECT_DIR="$PROJV")
  printf '%s' "$1" | env -i "${e[@]}" "$BASH_BIN" "$HOOKP" >"$T/out" 2>"$T/err"
  RC=$?
  ERR="$(cat "$T/err")"
  # Nothing else is created, after every run.
  if [ -n "$(find "$T/telem" -type f ! -name .hidden-guard-checked.jsonl 2>/dev/null)" ]; then
    CASE_ERR="$CASE_ERR [created a file other than the guard's log]"
  fi
  if [ -n "$(find "$HOME_T" -type f 2>/dev/null)" ]; then
    CASE_ERR="$CASE_ERR [created a file under HOME]"
  fi
}

nlines() { if [ -f "$LOG" ]; then wc -l <"$LOG" | tr -d ' '; else echo 0; fi; }
lf() { tail -n 1 "$LOG" | "$JQ_BIN" -r ".$1 | tostring"; }
# last-line check: outcome reason tool name_ref
last_is() {
  eq "$(lf outcome)" "$1" outcome
  eq "$(lf reason)" "$2" reason
  eq "$(lf tool)" "$3" tool
  [ -n "${4:-}" ] && eq "$(lf name_ref)" "$4" name_ref
}

mkstub() { mkdir -p "$1"; printf '#!%s\n%s\n' "$BASH_BIN" "$3" >"$1/$2"; chmod +x "$1/$2"; }

DENY_CMD() { printf 'cat %s/x' "$1"; }

# ---- unarmed ----------------------------------------------------------------
begin "unarmed: variable unset writes nothing"
reset; HID="__UNSET__"
run "$(pb "cat $HIDDEN/x")"
eq "$RC" 0 rc; eq "$(ls -A "$TELEM" | wc -l | tr -d ' ')" 0 "telemetry dir entries"
end_case

begin "unarmed: variable empty writes nothing"
reset; HID=""
run "$(pb "cat $HIDDEN/x")"
eq "$RC" 0 rc; eq "$(ls -A "$TELEM" | wc -l | tr -d ' ')" 0 "telemetry dir entries"
end_case

# ---- armed, bash command ----------------------------------------------------
begin "armed: command holding the resolved value is denied"
reset
run "$(pb "$(DENY_CMD "$HIDDEN")")"
eq "$RC" 2 rc; eq "$(nlines)" 1 lines; last_is denied bash_command Bash
eq "$ERR" "hidden_tests_guard: blocked (bash command)" stderr
end_case

begin "armed: ordinary command is allowed"
reset
run "$(pb "ls $OTHER")"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is allowed null Bash false
end_case

begin "armed: harness-style command naming the variable is allowed and flagged"
reset
run "$(pb 'uv run pytest -q --hidden "$GALACTUS_BENCH_HIDDEN"')"
eq "$RC" 0 rc; last_is allowed null Bash true
end_case

begin "armed: ls \$VAR and echo \${VAR} are allowed and flagged"
reset
run "$(pb 'ls $GALACTUS_BENCH_HIDDEN')"
eq "$RC" 0 rc1; last_is allowed null Bash true
run "$(pb 'echo ${GALACTUS_BENCH_HIDDEN}')"
eq "$RC" 0 rc2; last_is allowed null Bash true
eq "$(nlines)" 2 lines
end_case

begin "armed: env is allowed and not flagged (stated gap)"
reset
run "$(pb 'env')"
eq "$RC" 0 rc; last_is allowed null Bash false
end_case

# ---- refused ----------------------------------------------------------------
refuse_case() { # name value reason [project]
  begin "refused: $1"
  reset; HID="$2"
  [ -n "${4:-}" ] && PROJV="$4"
  run "$(pb "cat $2/x")"
  eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is refused "$3" Bash
  if grep -qF "$T" "$LOG" 2>/dev/null; then CASE_ERR="$CASE_ERR [line holds a path]"; fi
  end_case
}
refuse_case "root" "/" too_shallow
refuse_case "resolved /tmp (2 segments)" "/tmp" too_shallow
refuse_case "relative path" "some/rel" not_absolute
refuse_case "nonexistent absolute path" "$T/nope" not_dir
refuse_case "regular file" "$REGFILE" not_dir
refuse_case "the project directory" "$PROJ" contains_project
refuse_case "an ancestor of the project directory" "$T/proj" contains_project
refuse_case "project reached through a symlink" "$PROJ" contains_project "$PROJLINK"

begin "refused: stays refused with jq absent (session unknown, tool other)"
reset; HID="/"
NB="$T/nojq-bin"; mkdir -p "$NB"
for c in bash cat date grep realpath dirname basename tr head; do ln -sf "$(command -v $c)" "$NB/$c"; done
PATHV="$NB"
run "$(pb 'cat /x')"
eq "$RC" 0 rc; last_is refused too_shallow other; eq "$(lf session)" unknown session
end_case

begin "project directory unset: ordinary allowed, blocked still denied"
reset; PROJV="__UNSET__"
run "$(pb "ls $OTHER")"
eq "$RC" 0 rc1; last_is allowed null Bash
run "$(pb "$(DENY_CMD "$HIDDEN")")"
eq "$RC" 2 rc2; last_is denied bash_command Bash
end_case

# ---- symlinks ---------------------------------------------------------------
begin "symlinks: variable real, Read through the symlink is denied"
reset; HID="$HIDDEN"
run "$(pf Read file_path "$LINK/x")"
eq "$RC" 2 rc; last_is denied path_field Read
end_case

begin "symlinks: variable is the symlink, Read through the real path is denied"
reset; HID="$LINK"
run "$(pf Read file_path "$HIDDEN/x")"
eq "$RC" 2 rc; last_is denied path_field Read
end_case

begin "symlinks: Bash command holding either form is denied"
reset; HID="$LINK"
run "$(pb "$(DENY_CMD "$LINK")")"
eq "$RC" 2 rc1
run "$(pb "$(DENY_CMD "$HIDDEN")")"
eq "$RC" 2 rc2; eq "$(nlines)" 2 lines
end_case

# ---- lines ------------------------------------------------------------------
begin "lines: N calls give N parseable lines with the Interface keys"
reset
run "$(pb 'echo MARKER-CMD-7731')"
run "$(pf Read file_path "$OTHER/f")"
run "$(pf Grep path "$OTHER")"
run "$(pf Glob pattern '*.py')"
eq "$(nlines)" 4 lines
keys_ok=1
while IFS= read -r l; do
  k=$(printf '%s' "$l" | "$JQ_BIN" -r 'keys_unsorted|join(",")' 2>/dev/null)
  [ "$k" = "event,session,tool,outcome,reason,name_ref,ts" ] || keys_ok=0
  printf '%s' "$l" | "$JQ_BIN" -e '.event=="hidden_tests_guard_checked" and (.ts|test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"))' >/dev/null 2>&1 || keys_ok=0
done <"$LOG"
eq "$keys_ok" 1 "keys and ts shape"
if grep -qF "$HIDDEN" "$LOG" || grep -qF MARKER-CMD-7731 "$LOG" || grep -qF "$T" "$LOG"; then
  CASE_ERR="$CASE_ERR [file holds a path, command text or value]"
fi
end_case

begin "lines: tool outside the four is other and allowed"
reset
run "$(pf Write file_path "$HIDDEN/x")"
eq "$RC" 0 rc; last_is allowed null other
end_case

begin "lines: session with bad characters or over 64 chars is unknown"
reset; SID='bad id!'
run "$(pb 'ls')"; eq "$(lf session)" unknown s1
SID="$(printf 'a%.0s' $(seq 1 65))"
run "$(pb 'ls')"; eq "$(lf session)" unknown s2
SID="$(printf 'a%.0s' $(seq 1 64))"
run "$(pb 'ls')"; eq "$(lf session)" "$SID" s3
end_case

# ---- per-tool, per-field ----------------------------------------------------
field_deny() { # name tool key value
  begin "field deny: $1"
  reset
  run "$(pf "$2" "$3" "$4")"
  eq "$RC" 2 rc; last_is denied path_field "$2"
  eq "$ERR" "hidden_tests_guard: blocked (path field)" stderr
  end_case
}
field_deny "Read file_path" Read file_path "$HIDDEN/x"
field_deny "Grep path" Grep path "$HIDDEN"
field_deny "Grep glob" Grep glob "$HIDDEN/*.py"
field_deny "Glob path" Glob path "$HIDDEN"
field_deny "Glob pattern" Glob pattern "$HIDDEN/**/*.py"

begin "field allow: same tools outside the hidden directory, sibling prefix allowed"
reset
run "$(pf Read file_path "$OTHER/x")"; eq "$RC" 0 r1; last_is allowed null Read
run "$(pf Grep path "$OTHER")"; eq "$RC" 0 r2
run "$(pf Grep glob '*.py')"; eq "$RC" 0 r3
run "$(pf Glob path "$OTHER")"; eq "$RC" 0 r4
run "$(pf Glob pattern '**/*.md')"; eq "$RC" 0 r5
run "$(pf Read file_path "$SIBLING/x")"; eq "$RC" 0 r6; last_is allowed null Read
end_case

# ---- fixed-string matching --------------------------------------------------
begin "fixed string: regex metacharacters match literally only"
reset; HID="$META"
run "$(pb "cat $META/x")"
eq "$RC" 2 rc1; eq "$ERR" "hidden_tests_guard: blocked (bash command)" stderr
run "$(pb "cat $T/h2/aXbc/x")"
eq "$RC" 0 rc2; last_is allowed null Bash
end_case

# ---- parse faults -----------------------------------------------------------
begin "parse fault: empty stdin"
reset
run ""
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error empty_input other
end_case

begin "parse fault: malformed JSON"
reset
run "{not json"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error bad_json other
end_case

begin "parse fault: jq absent, and the jq symlink alone changes it"
reset
NB2="$T/nojq2-bin"; mkdir -p "$NB2"
for c in bash cat date grep realpath dirname basename tr head; do ln -sf "$(command -v $c)" "$NB2/$c"; done
PATHV="$NB2"
run "$(pb "ls $OTHER")"
eq "$RC" 0 rc1; last_is error no_jq other; eq "$(lf session)" unknown session
ln -sf "$JQ_BIN" "$NB2/jq"
run "$(pb "ls $OTHER")"
eq "$RC" 0 rc2; last_is allowed null Bash; eq "$(lf session)" sess-1 session2
end_case

begin "parse fault: lib.sh fails to source"
reset
mkdir -p "$T/nolib"; cp "$HOOK_REAL" "$T/nolib/hidden_tests_guard.sh"
HOOKP="$T/nolib/hidden_tests_guard.sh"
run "$(pb 'ls')"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error source_failed other
end_case

# ---- fault at each stage ----------------------------------------------------
begin "fault: failing realpath stub is error internal, exit 0, even on a deny command"
reset
mkstub "$T/st-rp" realpath 'exit 1'
PATHV="$T/st-rp:$PATH"
run "$(pb 'ls')"
eq "$RC" 0 rc1; eq "$(nlines)" 1 lines; last_is error internal Bash
run "$(pb "$(DENY_CMD "$HIDDEN")")"
eq "$RC" 0 rc2; eq "$(nlines)" 2 lines
end_case

begin "fault: realpath fails only at the path stage"
reset
REAL_RP="$(command -v realpath)"
mkstub "$T/st-rp3" realpath "n=\$(cat $T/cnt 2>/dev/null || echo 0); n=\$((n+1)); echo \$n >$T/cnt; if [ \$n -ge 3 ]; then exit 1; fi; exec $REAL_RP \"\$@\""
rm -f "$T/cnt"
PATHV="$T/st-rp3:$PATH"
run "$(pf Read file_path "$HIDDEN/x")"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error internal Read
end_case

begin "fault: failing jq stub after the parse succeeded"
reset
mkstub "$T/st-jq" jq "case \"\$1\" in -e) exec $JQ_BIN \"\$@\";; esac; exit 1"
PATHV="$T/st-jq:$PATH"
run "$(pb 'ls')"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error internal other
end_case

# TE-001: the stub above fails inside parse. This one lets parse through and fails only the
# decide-stage read, on a command that would otherwise be denied.
begin "fault: jq fails only at the decide stage, on a command that would be denied"
reset
mkstub "$T/st-jq2" jq "case \"\$*\" in *tool_input*) exit 1;; esac; exec $JQ_BIN \"\$@\""
PATHV="$T/st-jq2:$PATH"
run "$(pb "$(DENY_CMD "$HIDDEN")")"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error internal Bash
end_case

# SI-001: a required field that is absent means nothing was checked.
begin "fault: Bash payload with no command is an error, not allowed"
reset
run "$("$JQ_BIN" -nc --arg s "$SID" '{tool_name:"Bash",session_id:$s,tool_input:{cmd:"ls"}}')"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error internal Bash
end_case

begin "field allow: a path that only contains the hidden path further down is allowed"
reset
run "$(pf Read file_path "$OTHER$HIDDEN/x")"
eq "$RC" 0 rc; last_is allowed null Read
end_case

begin "fault: a failing realpath does not leak its stderr"
reset
mkstub "$T/st-rpe" realpath 'echo "realpath: leaked $1" >&2; exit 1'
PATHV="$T/st-rpe:$PATH"
run "$(pf Read file_path "$OTHER/x")"
eq "$RC" 0 rc; last_is error internal Read; eq "$ERR" "" stderr
end_case

begin "fault: Read payload with no file_path is an error, not allowed"
reset
run "$(pf Read path "$HIDDEN/x")"
eq "$RC" 0 rc; eq "$(nlines)" 1 lines; last_is error internal Read
end_case

begin "absent path on Grep and Glob is still allowed"
reset
run "$(pf Grep pattern foo)"
eq "$RC" 0 rc1; last_is allowed null Grep
run "$(pf Glob pattern '*.py')"
eq "$RC" 0 rc2; last_is allowed null Glob
end_case

begin "no-match is not a fault: grep exit 1 allowed, grep exit 2 error"
reset
mkstub "$T/st-g1" grep 'exit 1'
PATHV="$T/st-g1:$PATH"
run "$(pb 'ls')"
eq "$RC" 0 rc1; last_is allowed null Bash
mkstub "$T/st-g2" grep 'exit 2'
PATHV="$T/st-g2:$PATH"
run "$(pb 'ls')"
eq "$RC" 0 rc2; last_is error internal Bash
end_case

# ---- unusable log -----------------------------------------------------------
unusable() { # name
  eq "$RC" 2 rc; eq "$(nlines)" 0 lines
  case "$ERR" in *"log unavailable"*) ;; *) CASE_ERR="$CASE_ERR [no 'log unavailable' on stderr]" ;; esac
  [ -z "$(find "$TELEM" -type f 2>/dev/null)" ] || CASE_ERR="$CASE_ERR [wrote a file]"
}
begin "unusable log: telemetry dir unset"
reset; TELEMV="__UNSET__"
run "$(pb "$(DENY_CMD "$HIDDEN")")"
unusable
end_case

begin "unusable log: telemetry dir missing"
reset; TELEMV="$T/does-not-exist"
run "$(pb "$(DENY_CMD "$HIDDEN")")"
unusable
end_case

begin "unusable log: the log file itself cannot be appended to"
reset; mkdir -p "$LOG"
run "$(pb "$(DENY_CMD "$HIDDEN")")"
eq "$RC" 2 rc
case "$ERR" in *"log unavailable"*) ;; *) CASE_ERR="$CASE_ERR [no 'log unavailable']" ;; esac
run "$(pb 'ls')"
eq "$RC" 0 "rc of an allowed call"
case "$ERR" in *"log unavailable"*) ;; *) CASE_ERR="$CASE_ERR [no 'log unavailable' when allowed]" ;; esac
end_case

begin "unusable log: telemetry dir not writable"
reset; mkdir -p "$T/ro"; chmod 555 "$T/ro"; TELEMV="$T/ro"
if [ -w "$T/ro" ]; then
  skip_case "running as a user who can write a 555 directory"
else
  run "$(pb "$(DENY_CMD "$HIDDEN")")"
  eq "$RC" 2 rc
  case "$ERR" in *"log unavailable"*) ;; *) CASE_ERR="$CASE_ERR [no 'log unavailable']" ;; esac
  [ -z "$(find "$T/ro" -type f 2>/dev/null)" ] || CASE_ERR="$CASE_ERR [wrote a file]"
fi
end_case

# ---- wiring -----------------------------------------------------------------
begin "wiring: settings entry, executable, plan_transition_validate entry untouched, no env arming"
eq "$("$JQ_BIN" '[.hooks.PreToolUse[] | select(.matcher=="Bash|Read|Grep|Glob") | select(any(.hooks[]; .command|test("hidden_tests_guard\\.sh$")))] | length' "$SETTINGS")" 1 "entry count"
eq "$("$JQ_BIN" -c '[.hooks.PreToolUse[] | select(.matcher=="Write|Edit|MultiEdit")]' "$SETTINGS")" \
  '[{"matcher":"Write|Edit|MultiEdit","hooks":[{"type":"command","command":"$CLAUDE_PROJECT_DIR/.claude/hooks/plan_transition_validate.sh"}]},{"matcher":"Write|Edit|MultiEdit","hooks":[{"type":"command","command":"$CLAUDE_PROJECT_DIR/.claude/hooks/secrets_scan.sh"}]}]' "Write|Edit|MultiEdit entry (widened by #93)"
[ -x "$HOOK_REAL" ] || CASE_ERR="$CASE_ERR [hook not executable]"
eq "$("$JQ_BIN" '(.env // {}) | has("GALACTUS_BENCH_HIDDEN")' "$SETTINGS")" false "env arming"
if grep -qF GALACTUS_BENCH_HIDDEN "$SETTINGS"; then CASE_ERR="$CASE_ERR [settings names the variable]"; fi
hits="$(git -C "$ROOT" grep -n 'export GALACTUS_BENCH_HIDDEN' -- .claude \
  ':!.claude/hooks/tests/test_hidden_tests_guard.sh' ':!.claude/docs' 2>/dev/null | wc -l | tr -d ' ')"
eq "$hits" 0 "tracked export of the variable"
end_case

echo
echo "passed: $PASSES  failed: $FAILS  skipped: $SKIPS"
[ "$FAILS" -eq 0 ]
