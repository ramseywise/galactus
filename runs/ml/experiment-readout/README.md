# experiment-readout

One readout over synthetic data with known effects. It exercises the template's
experiment and causal toolkit (`ml/stats_testing`: power, CUPED, O'Brien-Fleming looks, SRM;
`ml/causal`: IPW, matching, DiD, RDD) and reports each result as an effect with its
interval, an ABSTAIN with the reason, or INCONCLUSIVE.

```bash
uv run python runs/ml/experiment-readout/src/run.py --out <dir> [--seed 0] [--seed-sweep 20]
uv run pytest runs/ml/experiment-readout/tests -q
```

Synthetic only: no in-repo dataset has a treatment split with a known effect. Output
(`readout.md`, `readout.json`) is not committed. Observational estimates always print the
assumption no diagnostic here can check (no unmeasured confounding); `ipw (hidden
confounder)` shows what that looks like when it fails. Not built: synthetic control, IV,
ratio-metric delta method, mSPRT, sensitivity bounds.
