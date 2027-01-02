#!/usr/bin/env bash
# scaffold_lock_guard.sh -- PreToolUse guard for Write|Edit|MultiEdit. Refuses a write to a
# file that a run's .scaffold.lock lists as `render`, and any write to a lock itself.
#
# The lock is the nearest .scaffold.lock above the target. No lock: the guard does not apply.
# A lock that cannot be read refuses the write (contract 6).
#
# Not covered: Bash writes, and `adapt` seams (tools/template/scaffold_verify.py checks both
# after the fact). A hook killed from outside (timeout, SIGKILL) fails open.
#
# A fault here blocks every Write and Edit. Way out: remove this hook's entry from
# .claude/settings.json in your own terminal.
#
# Plan: .claude/docs/plans/2027-01-02-scaffold-lock-write-guard.md

# Under `set -e` a crash exits 1, which does not block. Every failure becomes 2.
trap 'rc=$?; [ "$rc" -eq 0 ] || exit 2' EXIT

hook_dir="${0%/*}"
[ "$hook_dir" = "$0" ] && hook_dir="."
# shellcheck source=lib.sh
source "$hook_dir/lib.sh" || exit 2
guard_needs_jq

refuse() { block "scaffold_lock_guard: $*; write refused"; }

# normalise <absolute path>: drops `.`, `..` and empty components, as text. Result in NORMAL.
normalise() {
  local part out=""
  local -a parts
  IFS=/ read -r -a parts <<<"$1"
  for part in ${parts[@]+"${parts[@]}"}; do
    case "$part" in
      ''|.) ;;
      ..) out="${out%/*}" ;;
      *) out="$out/$part" ;;
    esac
  done
  NORMAL="${out:-/}"
}

# resolve <absolute path>: symlinks and `..` resolved on the longest existing ancestor, the
# rest appended. Result in NORMAL.
resolve() {
  local p="$1" rest="" out
  while [ ! -e "$p" ]; do
    rest="/${p##*/}$rest"
    p="${p%/*}"
    [ -n "$p" ] || p="/"
  done
  out="$(realpath "$p")" || refuse "cannot resolve $p"
  normalise "$out$rest"
}

# check <resolved target>: refuses a lock, and a `render` entry of the nearest lock above.
check() {
  local target="$1" run lock renders entry relative
  [[ "${target##*/}" == ".scaffold.lock" ]] && refuse "$target is a scaffold lock"

  run="${target%/*}"
  until [ -e "$run/.scaffold.lock" ] || [ -L "$run/.scaffold.lock" ]; do
    [ -n "$run" ] || return 0
    run="${run%/*}"
  done
  lock="$run/.scaffold.lock"

  [ -f "$lock" ] && [ ! -L "$lock" ] && [ -r "$lock" ] || refuse "cannot read $lock"
  jq -es 'length == 1 and (.[0].files | type == "array")
    and all(.[0].files[]; (.path | type == "string") and (.class == "render" or .class == "adapt"))' \
    "$lock" >/dev/null 2>&1 || refuse "cannot read $lock"
  renders="$(jq -r '.files[] | select(.class == "render") | .path' "$lock")" \
    || refuse "cannot read $lock"

  relative="${target#"$run"/}"
  while IFS= read -r entry; do
    [ -n "$entry" ] || continue
    # -ef: the same file, through a link or another spelling. The text match also covers a
    # render file that has been deleted.
    if [ "$target" -ef "$run/$entry" ] || [[ "$relative" == "$entry" ]]; then
      refuse "$run/$entry is owned by the template (class render in $lock)"
    fi
  done <<<"$renders"
}

path="$(jq -ers 'if length == 1 then .[0].tool_input.file_path else empty end
  | select(type == "string" and length > 0)' <<<"$_HOOK_INPUT" 2>/dev/null)" \
  || refuse "no file_path can be read from the payload"
[[ "$path" == *$'\n'* ]] && refuse "the path holds a newline"
case "$path" in
  /*) ;;
  *)
    cwd="$(claude_cwd)"
    case "$cwd" in /*) ;; *) refuse "relative path $path with no usable cwd" ;; esac
    path="$cwd/$path"
    ;;
esac

# Names match ignoring case: the filesystem may.
shopt -s nocasematch

# A tool may drop `..` as text before it opens the file, or leave it to the filesystem.
# The two differ after a directory symlink, so both readings are checked.
resolve "$path"
check "$NORMAL"
normalise "$path"
resolve "$NORMAL"
check "$NORMAL"
exit 0
