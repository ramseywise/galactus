# Evals

Refs (read before writing code here): `~/.claude/refs/ml.md` (skip if absent on this machine)

- Metrics logged as structured fields, not prints; always compare against a naive baseline.
- `agent/` is stdlib-only and imports nothing else in this tree; keep it import-free so it can be copied into a run.
