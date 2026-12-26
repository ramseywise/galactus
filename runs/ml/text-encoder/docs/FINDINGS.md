# Findings: TF-IDF, from-scratch neural models and fine-tuned DistilBERT on 20 newsgroups

Run 2026-12-25, CPU, seed 42, `docs/summary.json`. Set: 20 newsgroups with headers, footers
and quotes removed, official by-date split, cleaned (empty, label-conflicting, duplicate and
cross-side texts removed): 10,963 train rows (9,866 fit, 1,097 validation) and 7,276 test
rows, 20 classes. Metric: macro-F1 over all 20 labels; intervals are a paired bootstrap over
test rows (1,000 resamples) and cover test-sample noise only. The two neural rows add a seed
spread over 3 seeds (42, 43, 44); DistilBERT is one seed. The majority-class floor is macro-F1
0.005; the learning check's pass line is 0.150.

| Model | Rows fitted on | Macro-F1 | 95% interval | Seed spread (mean, min to max) | Fit seconds | Latency batch 1, median / p95 ms | State MB |
|---|---|---|---|---|---|---|---|
| TF-IDF + logistic (the baseline) | 9,866 | 0.681 | 0.671 to 0.691 | n/a (deterministic) | 9 | not timed | n/a |
| DistilBERT, float, 3 epochs, max length 64 | 9,866 | 0.668 | 0.658 to 0.677 | one seed | 587 | 14.6 / 39.1 | 268 |
| DistilBERT, dynamic int8 | 9,866 | 0.663 | 0.653 to 0.673 | one seed | none (copy) | 25.8 / 46.7 | 139 |
| Embedding bag (mean), 8 epochs, max length 64 | 9,866 | 0.595 | 0.583 to 0.606 | 0.592, 0.591 to 0.595 | 10 | 0.05 / 0.13 | 7.7 |
| GRU, 8 epochs, max length 64 | 9,866 | 0.413 | 0.403 to 0.423 | 0.422, 0.413 to 0.435 | 89 | 0.46 / 0.62 | 7.8 |
| TF-IDF on all cleaned train rows (more data, not the comparison) | 10,963 | 0.686 | 0.676 to 0.696 | n/a | 14 | not timed | n/a |

**Result: TF-IDF beat every neural model, which is what the course notes predicted.**
Differences against TF-IDF (paired bootstrap, interval excludes 0 in each case): embedding
bag -0.086 (-0.097 to -0.075), GRU -0.269 (-0.281 to -0.256), DistilBERT -0.013 (-0.024 to
-0.003). Ranked: TF-IDF, DistilBERT, bag, GRU. The seed spread of the two from-scratch rows
(0.004 and 0.022 wide) is far smaller than their gaps to TF-IDF, so the ranking is not a seed
accident. Nothing was tuned: one setting per model, chosen before the run.

**Why the from-scratch models lose here (a reading, not tested).** The bag has no word order
and no pretrained vectors, so it learns 20-class word weights from 9.9k documents, which is
what a linear model on TF-IDF does with a better-conditioned input. The GRU is the weakest:
its training loss fell to 0.09 while validation macro-F1 stayed at 0.48, so it overfits the
train rows; text cut at 64 tokens also drops most of each document. Longer inputs, more
regularisation or pretrained vectors might change that, and this run does not say they would
not. Pretrained vectors were out of scope (offline rule).

**Cost.** The bag fits in about the time TF-IDF takes (10 s against 9 s) and answers in
0.05 ms; the GRU takes 89 s for 8 epochs and 0.46 ms; DistilBERT takes 587 s and 14.6 ms. The
DistilBERT fit time is wall clock on a machine that may have been shared with other jobs (the
earlier run on this set measured 471 s), so read the ratio, not the second.

**Encoder vs int8.** Macro-F1 moved by -0.005 (not below the -0.02 line). The saved state is
139 MB against 268 MB. Batch-1 latency was worse for int8 (25.8 ms against 14.6 ms median),
so on this CPU dynamic int8 buys size, not speed.

**Leakage checks.** The same baseline with headers kept scores 0.834 against 0.686 stripped
(gap 0.148), which is what stripping is for; the stripped TF-IDF score is inside the 0.3 to
0.95 band, so no flag was raised. Each neural vocabulary is asserted to be built from the fit
rows only (`assert_vocab_from_fit_only`, run on seed 42 for each arch, test rows included in
the "other" set), and the dedupe/cross-side removal runs before the split.

Limits. One setting per model, no tuning. DistilBERT is one seed. The latency table is one
machine and TF-IDF latency is not timed. No pretrained embeddings, no attention, no text-CNN
or LSTM.
