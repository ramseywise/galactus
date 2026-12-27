#!/usr/bin/env bash
# Size rule for a review brief: measure the diff the reporters will be handed.
#
#   brief_size.sh <base> [--brief <file>] [--override "<reason>"]
#
# Prints per-file patch bytes, largest first. Exits 1 above the cap (default 400000
# bytes, about half a 200k-token window at 4 bytes a token; BRIEF_SIZE_CAP overrides
# it, for tests). Never truncates. Exit 2 means "no input": a base that does not
# resolve, an empty diff, or an empty --override reason. An empty diff is not under
# the cap, it is no input (context-brief.md, Empty-input rule).
set -euo pipefail

CAP="${BRIEF_SIZE_CAP:-400000}"
base="${1:-}"
[ -n "$base" ] || { echo "usage: brief_size.sh <base> [--brief <file>] [--override <reason>]" >&2; exit 2; }
shift
brief="" override="" have_override=0
while [ $# -gt 0 ]; do
  case "$1" in
    --brief) brief="${2:-}"; shift 2 ;;
    --override) override="${2:-}"; have_override=1; shift 2 ;;
    *) echo "brief_size.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
if [ "$have_override" -eq 1 ] && [ -z "${override//[[:space:]]/}" ]; then
  echo "brief_size.sh: --override needs a non-empty reason" >&2
  exit 2
fi

git rev-parse --verify "$base" >/dev/null 2>&1 || { echo "brief_size.sh: base '$base' does not resolve (shallow clone?)" >&2; exit 2; }
files=$(git diff "$base...HEAD" --name-only)
[ -n "$files" ] || { echo "brief_size.sh: empty diff against $base; no input, not under the cap" >&2; exit 2; }

table="" total=0 nfiles=0
while IFS= read -r f; do
  n=$(git diff "$base...HEAD" -- "$f" | wc -c | tr -d ' ')
  table+="$n $f"$'\n'
  total=$((total + n))
  nfiles=$((nfiles + 1))
done <<<"$files"
sorted=$(printf '%s' "$table" | sort -rn)

if [ -n "$brief" ]; then
  [ -f "$brief" ] || { echo "brief_size.sh: --brief file '$brief' not found" >&2; exit 2; }
  bn=$(wc -c < "$brief" | tr -d ' ')
  total=$((total + bn))
  echo "brief file $brief: $bn bytes (added to the diff total)"
else
  echo "measuring the diff only" >&2
fi

printf '%s\n' "$sorted"
echo "total: $total bytes, cap: $CAP, files: $nfiles"

[ "$total" -gt "$CAP" ] || exit 0

if [ "$nfiles" -eq 1 ]; then
  only=$(printf '%s' "$sorted" | head -1 | cut -d' ' -f2-)
  msg="single file $only is $total bytes, over the cap: split by hunk or review the file alone with --override"
else
  msg="over the cap by $((total - CAP)) bytes: split the review by path (largest files first above) and run it per group"
fi

if [ "$have_override" -eq 1 ]; then
  echo "OVERRIDE: $override"
  root=$(git rev-parse --show-toplevel)
  mkdir -p "$root/.claude/logs"
  printf '{"ts":"%s","base":"%s","bytes":%d,"reason":"%s"}\n' \
    "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$base" "$total" \
    "$(printf '%s' "$override" | tr '"\\' "'/" | tr -d '\000-\037')" \
    >> "$root/.claude/logs/brief-size-overrides.jsonl"
  exit 0
fi
echo "$msg" >&2
exit 1
