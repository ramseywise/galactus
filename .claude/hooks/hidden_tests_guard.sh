#!/usr/bin/env bash
# hidden_tests_guard.sh -- PreToolUse tripwire and audit log for the benchmark's hidden
# test directory. A TRIPWIRE, NOT A BOUNDARY.
#
# Armed only when GALACTUS_BENCH_HIDDEN is set and passes the arm check (an absolute
# existing directory, at least 3 path segments once symlinks are resolved, and neither
# equal to nor an ancestor of CLAUDE_PROJECT_DIR). Unset or empty: exit 0 before anything
# else, nothing written. The operator sets it on the launch command of one session only.
#
# What it does, per Bash, Read, Grep or Glob call that reaches `finish`:
#   - appends one line to <CLAUDE_TELEMETRY_DIR>/.hidden-guard-checked.jsonl (the raw value
#     the session was launched with, captured before lib.sh rewrites it). The line holds
#     fixed words only: no command text, no path, no variable value.
#   - denies (exit 2) a Bash command whose text contains the variable's value (raw or
#     resolved form), and a Read/Grep/Glob call whose path field resolves into the hidden
#     directory. Grep `glob` and Glob `pattern` are plain substring matches.
#   - flags (name_ref true) a Bash command that names the variable, and allows it: the
#     benchmark harness's own command does.
#
# Fail open on a hook fault. This is the recorded contract 6 exception (decision of
# 2026-12-15 in the plan): an audit log is not an access check, a fault leaves the session
# where it is with no hook registered, and the fault is written as outcome `error`, on
# which the harness refuses to score. It covers this hook only.
#
# Accepted gaps (not a boundary): parent-directory searches, Write and Edit, directory
# listing, constructed or indirect paths, relative paths, any path field outside the list
# above, editing the hook or settings, any alias of the hidden directory other than the
# raw and resolved value, `env`/`printenv`/`set` revealing the value without the name, and
# a forged or deleted log (honest-builder scope). A hook killed from outside (timeout,
# SIGKILL) never reaches `finish` and leaves no line. `jq` is a named dependency.
#
# Plan: .claude/docs/plans/2026-12-15-benchmark-hidden-tripwire.md

# 1. Unarmed: nothing else happens.
[ -n "${GALACTUS_BENCH_HIDDEN:-}" ] || exit 0

decision="error"   # allowed | denied | error | refused
reason="internal"
tool="other"
session="unknown"
flag="false"       # name_ref
final=0            # 1 once refused / a named error is decided: nothing later changes it
H_RES=""
RESOLVED=""
FIELD=""
RAW_TELEM=""
LOG_NAME=".hidden-guard-checked.jsonl"

# 5. The only writer and the only exit.
finish() {
  trap - EXIT
  set +e +u
  local rc=0 outcome="$decision" rj ts line
  case "$decision" in
    allowed|denied|error|refused) ;;
    *) outcome="error"; reason="internal" ;;
  esac
  [ "$outcome" = "denied" ] && rc=2
  if [ "$outcome" = "allowed" ] || [ -z "$reason" ]; then rj="null"; else rj="\"$reason\""; fi
  if [ "$outcome" = "denied" ]; then
    case "$reason" in
      bash_command) printf 'hidden_tests_guard: blocked (bash command)\n' >&2 || true ;;
      path_field) printf 'hidden_tests_guard: blocked (path field)\n' >&2 || true ;;
    esac
  fi
  if [ -n "$RAW_TELEM" ] && [ -d "$RAW_TELEM" ] && [ -w "$RAW_TELEM" ]; then
    ts="$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null)" || ts=""
    line="$(printf '{"event":"hidden_tests_guard_checked","session":"%s","tool":"%s","outcome":"%s","reason":%s,"name_ref":%s,"ts":"%s"}' \
      "$session" "$tool" "$outcome" "$rj" "$flag" "$ts")" || line=""
    if [ -n "$line" ]; then
      printf '%s\n' "$line" 2>/dev/null >>"$RAW_TELEM/$LOG_NAME" \
        || printf 'hidden_tests_guard: log unavailable\n' >&2 || true
    fi
  else
    printf 'hidden_tests_guard: log unavailable\n' >&2 || true
  fi
  exit "$rc"
}

# 2. The trap precedes lib.sh and every realpath.
trap finish EXIT
RAW_TELEM="${CLAUDE_TELEMETRY_DIR:-}"

fault() { if [ "$final" -eq 0 ]; then decision="error"; reason="$1"; final=1; fi; }
refuse() { if [ "$final" -eq 0 ]; then decision="refused"; reason="$1"; final=1; fi; }

# 3. Source lib.sh; it applies `set -euo pipefail`, which must not outlive this line.
hook_dir="${0%/*}"
[ "$hook_dir" = "$0" ] && hook_dir="."
reason="source_failed"
if source "$hook_dir/lib.sh"; then
  reason="internal"
  set +e +u +o pipefail
else
  set +e +u +o pipefail
  final=1
  exit 0
fi

# resolve <absolute path>: symlinks resolved on the longest existing ancestor, the rest
# appended. Result in RESOLVED; returns 1 on a fault.
resolve() {
  local p="$1" rest="" base head out d
  while [ -n "$p" ] && [ ! -e "$p" ]; do
    base="${p##*/}"
    rest="/${base}${rest}"
    head="${p%/*}"
    [ "$head" = "$p" ] && return 1
    p="$head"
    [ -z "$p" ] && p="/"
  done
  [ -n "$p" ] || return 1
  if command -v realpath >/dev/null 2>&1; then
    out="$(realpath "$p" 2>/dev/null)" || return 1
  elif [ -d "$p" ]; then
    out="$(cd -P "$p" 2>/dev/null && pwd -P)" || return 1
  else
    d="${p%/*}"; [ -z "$d" ] && d="/"
    out="$(cd -P "$d" 2>/dev/null && pwd -P)" || return 1
    out="${out%/}/${p##*/}"
  fi
  [ -n "$out" ] || return 1
  [ "$out" = "/" ] && out=""
  RESOLVED="${out}${rest}"
  [ -n "$RESOLVED" ] || RESOLVED="/"
  return 0
}

count_segments() {
  local -a parts
  local n=0 s
  IFS=/ read -r -a parts <<<"$1"
  for s in "${parts[@]}"; do [ -n "$s" ] && n=$((n + 1)); done
  echo "$n"
}

# has <haystack> <needle>: fixed-string. 0 match, 1 no match, 2 fault.
has() {
  local rc
  [ -n "$2" ] || return 1
  grep -qF -e "$2" <<<"$1" 2>/dev/null
  rc=$?
  [ "$rc" -le 1 ] && return "$rc"
  return 2
}

arm_check() {
  local h="$GALACTUS_BENCH_HIDDEN" n p
  case "$h" in /*) ;; *) refuse not_absolute; return ;; esac
  [ -d "$h" ] || { refuse not_dir; return; }
  resolve "$h" || { fault internal; return; }
  H_RES="$RESOLVED"
  n="$(count_segments "$H_RES")"
  if [ "${n:-0}" -lt 3 ]; then refuse too_shallow; return; fi
  if [ -n "${CLAUDE_PROJECT_DIR:-}" ]; then
    case "$CLAUDE_PROJECT_DIR" in
      /*)
        resolve "$CLAUDE_PROJECT_DIR" || { fault internal; return; }
        p="$RESOLVED"
        case "$p/" in "$H_RES/"*) refuse contains_project; return ;; esac
        ;;
    esac
  fi
}

parse() {
  local t s
  if [ -z "$_HOOK_INPUT" ]; then fault empty_input; return; fi
  if ! command -v jq >/dev/null 2>&1; then fault no_jq; return; fi
  if ! jq -e 'type=="object"' <<<"$_HOOK_INPUT" >/dev/null 2>&1; then fault bad_json; return; fi
  t="$(jq -r '.tool_name // empty' <<<"$_HOOK_INPUT" 2>/dev/null)" || { fault internal; return; }
  case "$t" in Bash|Read|Grep|Glob) tool="$t" ;; *) tool="other" ;; esac
  s="$(jq -r '.session_id // empty' <<<"$_HOOK_INPUT" 2>/dev/null)" || { fault internal; return; }
  if [[ "$s" =~ ^[A-Za-z0-9_-]{1,64}$ ]]; then session="$s"; fi
}

# field <jq path>: value in FIELD; returns 1 on a fault.
field() {
  FIELD="$(jq -r "$1 // empty" <<<"$_HOOK_INPUT" 2>/dev/null)" || return 1
  return 0
}

# need <jq path>: as field, but an absent or empty value is a fault too. A Bash call always has
# a command and a Read always has a file_path, so a missing one means the payload shape changed
# and nothing was checked; that must not be logged as `allowed` (SI-001).
need() {
  field "$1" || return 1
  [ -n "$FIELD" ]
}

# hit_text <text>: sets HIT=1 when it holds the raw or resolved value. Returns 1 on a fault.
HIT=0
hit_text() {
  local rc
  has "$1" "$GALACTUS_BENCH_HIDDEN"; rc=$?
  [ "$rc" -eq 2 ] && return 1
  [ "$rc" -eq 0 ] && { HIT=1; return 0; }
  has "$1" "$H_RES"; rc=$?
  [ "$rc" -eq 2 ] && return 1
  [ "$rc" -eq 0 ] && HIT=1
  return 0
}

# hit_path <path>: sets HIT=1 when the resolved path is inside the resolved value, at a
# segment boundary. Relative paths are an accepted gap. Returns 1 on a fault.
hit_path() {
  case "$1" in /*) ;; *) return 0 ;; esac
  resolve "$1" || return 1
  case "$RESOLVED/" in "$H_RES/"*) HIT=1 ;; esac
  return 0
}

decide() {
  local cmd rc
  HIT=0
  case "$tool" in
    Bash)
      need '.tool_input.command' || { fault internal; return; }
      cmd="$FIELD"
      has "$cmd" "GALACTUS_BENCH_HIDDEN"; rc=$?
      [ "$rc" -eq 2 ] && { fault internal; return; }
      [ "$rc" -eq 0 ] && flag="true"
      hit_text "$cmd" || { fault internal; return; }
      if [ "$HIT" -eq 1 ]; then decision="denied"; reason="bash_command"; final=1; return; fi
      ;;
    Read)
      need '.tool_input.file_path' || { fault internal; return; }
      hit_path "$FIELD" || { fault internal; return; }
      ;;
    Grep)
      field '.tool_input.path' || { fault internal; return; }
      hit_path "$FIELD" || { fault internal; return; }
      if [ "$HIT" -eq 0 ]; then
        field '.tool_input.glob' || { fault internal; return; }
        hit_text "$FIELD" || { fault internal; return; }
      fi
      ;;
    Glob)
      field '.tool_input.path' || { fault internal; return; }
      hit_path "$FIELD" || { fault internal; return; }
      if [ "$HIT" -eq 0 ]; then
        field '.tool_input.pattern' || { fault internal; return; }
        hit_text "$FIELD" || { fault internal; return; }
      fi
      ;;
  esac
  if [ "$HIT" -eq 1 ]; then decision="denied"; reason="path_field"; else decision="allowed"; reason=""; fi
  final=1
}

# 4. Arm check, parse, decide: each only assigns the state variables.
arm_check
parse
[ "$final" -eq 0 ] && decide
exit 0
