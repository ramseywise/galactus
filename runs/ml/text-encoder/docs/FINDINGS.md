# Findings: fine-tuned DistilBERT against TF-IDF on 20 newsgroups

Run 2026-12-25, CPU, one seed (42), `docs/summary.json`. Set: 20 newsgroups with headers,
footers and quotes removed, official by-date split, cleaned (empty, label-conflicting,
duplicate and cross-side texts removed): 10,963 train rows (9,866 fit, 1,097 validation) and
7,276 test rows, 20 classes. Metric: macro-F1 over all 20 labels; intervals are a paired
bootstrap over test rows (1,000 resamples) and cover test-sample noise only, not seed-to-seed
training variance.

| Model | Rows fitted on | Macro-F1 | 95% interval | Fit seconds |
|---|---|---|---|---|
| TF-IDF + logistic (the baseline) | 9,866 | 0.681 | 0.671 to 0.691 | 8 |
| DistilBERT, float, 3 epochs, max length 64 | 9,866 | 0.668 | 0.658 to 0.677 | 471 |
| DistilBERT, dynamic int8 | 9,866 | 0.663 | 0.653 to 0.673 | none (copy of the float model) |
| TF-IDF on all cleaned train rows (more data, not the comparison) | 10,963 | 0.686 | 0.676 to 0.696 | 13 |

**Result: TF-IDF beat the encoder.** The difference, encoder minus TF-IDF, is -0.013 with
interval -0.024 to -0.003, which excludes 0, and the baseline wins in 99.2% of resamples. The
encoder learned (all 20 classes predicted, loss fell from 1.46 to 0.43, macro-F1 far above the
0.15 floor) and was not stopped by its budget; it is simply no better on this set, at about 59
times the fit time of the baseline.

**int8.** Macro-F1 moved by -0.005 (not below the -0.02 line, so not "degraded"). The saved
state is 139 MB against 268 MB. On this CPU, batch-1 latency was worse, not better: median 15.5
ms (p95 35.9) for int8 against 9.3 ms (p95 11.3) for float, 200 calls after warm-up. Dynamic
int8 here buys size, not speed.

**Leakage sensitivity (diagnostic, not part of the comparison).** The same baseline with
headers kept scores 0.834 against 0.686 stripped, a gap of 0.148, which is what stripping is
for. The stripped TF-IDF score is inside the 0.3 to 0.95 band the plan set, so no leakage flag
was raised.

Limits. One seed. No hyperparameter tuning of either model. Three epochs at max length 64;
longer inputs or more epochs might move the encoder, and this run does not say they would not.
The latency table is one machine. Quantisation is dynamic int8 on one encoder only.
