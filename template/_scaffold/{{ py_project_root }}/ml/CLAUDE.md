# ML

Refs (read before writing code here): `~/.claude/refs/ml.md` (skip if absent on this machine)

`ml/policy/`: offline bandit policies and off-policy value estimators (support check, estimated propensities, user-clustered interval). Synthetic-tested; propensities are estimated, so results are conditional on the recorded columns.

`ml/pipeline/`: plain per-date runner (score, drift, lineage), backfill and CLI; no scheduler. Steps take the partition as an argument and never read the clock; see the README section before changing exit codes or the run-tree.
