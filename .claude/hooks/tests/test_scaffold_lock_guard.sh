#!/usr/bin/env bash
# Shell test for scaffold_lock_guard.sh: a Write, Edit or MultiEdit on a `render` file of a
# .scaffold.lock, or on a lock, is refused, and so is a write under a lock that cannot be
# read. Locks are hand-written and payloads synthetic: no live session is exercised.
#
# Plan: .claude/docs/plans/2027-01-02-scaffold-lock-write-guard.md, steps 3 and 4.
#
# Run: bash .claude/hooks/tests/test_scaffold_lock_guard.sh

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
HOOKS="$ROOT/.claude/hooks"
GUARD="$HOOKS/scaffold_lock_guard.sh"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/lockguard.XXXXXX")" && pwd -P)"
trap 'rm -rf "$T"' EXIT

PASSES=0
FAILS=0
eq() {
  if [ "$2" = "$3" ]; then PASSES=$((PASSES + 1)); echo "PASS $1"
  else FAILS=$((FAILS + 1)); echo "FAIL $1: got '$2' want '$3'"; fi
}

# make_run <dir>: a run with one render file, one adapt file and one worker file's room.
make_run() {
  mkdir -p "$1/src/observability" "$1/src/agents"
  echo x >"$1/src/observability/tracing.py"
  echo x >"$1/src/agents/settings.py"
  cat >"$1/.scaffold.lock" <<'EOF'
{"state": "complete", "files": [
  {"path": "src/observability/tracing.py", "class": "render"},
  {"path": "src/agents/settings.py", "class": "adapt"}]}
EOF
}

# payload <tool> <file_path> [cwd]
payload() {
  jq -cn --arg t "$1" --arg f "$2" --arg c "${3:-}" \
    '{tool_name:$t, tool_input:{file_path:$f, content:"y"}} + (if $c == "" then {} else {cwd:$c} end)'
}

# run_hook <hook path> <payload> [PATH]: invoked by path, from a cwd outside the hooks
# directory. Prints the exit status; stderr lands in $T/err.
run_hook() {
  ( cd "$T" && env -i PATH="${3:-$PATH}" HOME="$T" CLAUDE_TELEMETRY_DIR="$T" \
      "$1" <<<"$2" >/dev/null 2>"$T/err" )
  echo $?
}
said() { grep -cF -e "$1" "$T/err"; }

blocks() {  # blocks <name> <file_path> <stderr text> [cwd] [tool]
  eq "blocks $1" "$(run_hook "$GUARD" "$(payload "${5:-Write}" "$2" "${4:-}")")" 2
  eq "blocks $1: says why" "$(said "$3")" 1
}
allows() { eq "allows $1" "$(run_hook "$GUARD" "$(payload "${3:-Write}" "$2")")" 0; }

RUN="$T/run"
make_run "$RUN"
RENDER="$RUN/src/observability/tracing.py"
OWNED="$RENDER is owned by the template"

eq "the hook is executable" "$([ -x "$GUARD" ] && echo yes || echo no)" yes

# ---- render files -----------------------------------------------------------
for tool in Write Edit MultiEdit; do
  blocks "$tool on a render file" "$RENDER" "$OWNED" "" "$tool"
done
ln -s "$RUN/src/observability" "$T/link"
blocks "through a directory symlink" "$T/link/tracing.py" "$OWNED"
ln -s "$RENDER" "$T/file-link.py"
blocks "through a file symlink" "$T/file-link.py" "$OWNED"
blocks "through .." "$RUN/src/agents/../observability/tracing.py" "$OWNED"
blocks "through .. after a missing directory" "$RUN/src/gone/../observability/tracing.py" "$OWNED"
mkdir -p "$T/elsewhere/deep"
ln -s "$T/elsewhere/deep" "$RUN/src/out"
blocks "through .. after a symlink, read as text" "$RUN/src/out/../observability/tracing.py" "$OWNED"
blocks "a relative path with cwd" "src/observability/tracing.py" "$OWNED" "$RUN"
blocks "a relative path with no cwd" "src/observability/tracing.py" "no usable cwd"
# Holds on a case-insensitive filesystem (same file) and elsewhere (same path ignoring case).
blocks "another letter case" "$RUN/src/observability/TRACING.py" "is owned by the template"

make_run "$T/deleted"
rm -r "$T/deleted/src/observability"
blocks "a deleted render file" "$T/deleted/src/observability/tracing.py" "is owned by the template"

# ---- the lock itself ---------------------------------------------------------
blocks "a write to the lock" "$RUN/.scaffold.lock" "is a scaffold lock"
blocks "the lock in another case" "$RUN/.Scaffold.LOCK" "is a scaffold lock"
blocks "a new nested lock" "$RUN/src/.scaffold.lock" "is a scaffold lock"
blocks "a lock outside any run" "$T/.scaffold.lock" "is a scaffold lock"

# ---- a lock that cannot be read ----------------------------------------------
broken() {  # broken <name>: $T/<name> is a run; the caller has damaged its lock
  blocks "under a $1 lock" "$T/$1/src/domain.py" "cannot read $T/$1/.scaffold.lock"
}
for name in truncated empty unknown-class two-documents directory dangling; do make_run "$T/$name"; done
printf '{"files": [' >"$T/truncated/.scaffold.lock"
: >"$T/empty/.scaffold.lock"
echo '{"files": [{"path": "a.py", "class": "mine"}]}' >"$T/unknown-class/.scaffold.lock"
echo '{"files": []} {"files": []}' >"$T/two-documents/.scaffold.lock"
rm "$T/directory/.scaffold.lock" && mkdir "$T/directory/.scaffold.lock"
rm "$T/dangling/.scaffold.lock" && ln -s "$T/nowhere" "$T/dangling/.scaffold.lock"
for name in truncated empty unknown-class two-documents directory dangling; do broken "$name"; done

# ---- a check that cannot run --------------------------------------------------
NOJQ="$T/nojq"
mkdir "$NOJQ"
for tool in bash cat basename realpath; do ln -s "$(command -v "$tool")" "$NOJQ/$tool"; done
eq "blocks with jq missing" "$(run_hook "$GUARD" "$(payload Write "$T/free.py")" "$NOJQ")" 2
eq "blocks with jq missing: says why" "$(said 'jq not found')" 1
for bad in 'not json' '' '{"tool_input":{}}' '{"tool_input":{"file_path":7}}'; do
  eq "blocks the payload '$bad'" "$(run_hook "$GUARD" "$bad")" 2
done

# ---- allowed ------------------------------------------------------------------
allows "an adapt file" "$RUN/src/agents/settings.py" Edit
allows "a new worker file in the run" "$RUN/src/new/domain.py"
allows "a file outside any run" "$T/free.py"

# ---- break-it ------------------------------------------------------------------
# The block cases above depend on one line: without it the render write goes through.
mkdir "$T/copy"
cp -p "$GUARD" "$HOOKS/lib.sh" "$T/copy/"
COPY="$T/copy/scaffold_lock_guard.sh"
eq "break-it: the unmodified copy blocks" "$(run_hook "$COPY" "$(payload Write "$RENDER")")" 2
eq "break-it: the unmodified copy blocks for the render reason" "$(said "$OWNED")" 1
sed 's|^      refuse "\$run/\$entry |      true "$run/$entry |' "$GUARD" >"$COPY"
eq "break-it: one line was changed" "$(diff "$GUARD" "$COPY" | grep -c '^>')" 1
eq "break-it: without the refusal the write is allowed" "$(run_hook "$COPY" "$(payload Write "$RENDER")")" 0
# A hook that is not executable exits 126, which does not block.
cp "$GUARD" "$COPY"
chmod -x "$COPY"
eq "break-it: a non-executable hook does not refuse" "$(run_hook "$COPY" "$(payload Write "$RENDER")")" 126

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
