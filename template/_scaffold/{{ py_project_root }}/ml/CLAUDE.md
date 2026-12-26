# ML

Refs (read before writing code here): `~/.claude/refs/ml.md` (skip if absent on this machine)

`ml/policy/`: offline bandit policies and off-policy value estimators (support check, estimated propensities, user-clustered interval). Synthetic-tested; propensities are estimated, so results are conditional on the recorded columns.

`ml/markov/`: discrete-time Markov chains (fit with optional smoothing, stationary, absorbing analysis, removal-effect journey attribution); numpy and scipy only, no HMM. Structure is read from raw counts, never the smoothed matrix. `Refusal` = the fit cannot support the question; `Abstain` = unseen state or zero-probability step; neither is ever mapped or returned as NaN/-inf.

`ml/pipeline/`: plain per-date runner (score, drift, lineage), backfill and CLI; no scheduler. Steps take the partition as an argument and never read the clock; see the README section before changing exit codes or the run-tree.
