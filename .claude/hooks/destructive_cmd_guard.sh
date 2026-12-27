#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lib.sh"
guard_needs_jq
cmd=$(claude_command)
# Match the stripped text so prose that merely names a destructive command in a heredoc
# body does not trip the guard; log the command as written.
#
# Two tiers. Tier 1 is unrecoverable and always blocked. Tier 2 (added 2026-11-20 for
# ledger row `update-ref-coverage`, which scored 0 because nothing watched these) is
# history/branch destruction that git can usually undo via reflog — blocked too, but with
# a message naming the escape hatch, since a deliberate `git branch -D` of a merged
# branch is legitimate and the user can rerun it with GALACTUS_ALLOW_GIT_DESTROY=1.
stripped=$(strip_heredoc_bodies "$cmd")

if printf '%s' "$stripped" | grep -qE 'rm -rf? +(/|~|\$HOME|\.\.)( |$)|rm -rf? +/\*|DROP (TABLE|DATABASE|SCHEMA)|TRUNCATE TABLE'; then
  log_event "destructive_cmd_guard" 2 "$cmd"
  block "Blocked: destructive command."
fi

git_destroy='git +(push +[^|;&]*(--delete|-d +|:[A-Za-z0-9_./-]+( |$))|branch +(-D|--delete +--force|-fd|-df) |update-ref +-d |reflog +expire +--expire=now|gc +--prune=now|filter-branch|filter-repo)'
if printf '%s' "$stripped" | grep -qE -- "$git_destroy"; then
  if [ "${GALACTUS_ALLOW_GIT_DESTROY:-}" = "1" ]; then
    log_event "destructive_cmd_guard" 0 "$cmd"
    warn "destructive_cmd_guard: git history/branch destruction allowed by GALACTUS_ALLOW_GIT_DESTROY=1."
    exit 0
  fi
  log_event "destructive_cmd_guard" 2 "$cmd"
  block "Blocked: this git command deletes a branch, remote ref, or history (push --delete / branch -D / update-ref -d / reflog expire / filter-*). Ramsey runs these herself; if she asked for it explicitly, rerun with GALACTUS_ALLOW_GIT_DESTROY=1."
fi
exit 0
