# text-encoder: fine-tuned DistilBERT against a TF-IDF baseline

One honest comparison on one public text set (20 newsgroups, 20 classes, headers, footers
and quotes removed, the official by-date split). Both models are scored on the same
cleaned test rows with macro-F1 and a paired bootstrap interval. "The encoder does not
beat the baseline" is a reportable result; a model that errors, is skipped, hits its time
budget or does not learn is recorded as such and carries no score.

Plan: `.claude/docs/plans/2026-12-25-template-text-encoder-finetune.md`.

```bash
# size the run (20 real training steps, prints the projected minutes)
HF_HUB_OFFLINE=1 uv run python runs/ml/text-encoder/run.py --source newsgroups --probe
# the real run; writes docs/summary.json
HF_HUB_OFFLINE=1 uv run python runs/ml/text-encoder/run.py --source newsgroups
# no data, no hub, seconds: a tiny random model on generated strings (harness check only)
uv run python runs/ml/text-encoder/run.py --source tiny --out /tmp/tiny.json
```

## What is fetched, and what is not

- **One data fetch, by hand.** The 20 newsgroups archive (about 14 MB) came from
  sklearn's `fetch_20newsgroups` archive URL into `data/sklearn_home/`, which is
  git-ignored. The loader (`ml.text.data`) passes `download_if_missing=False` on every call,
  so a missing cache is an error (`data: missing`, exit 2), never a fetch.
- **No model fetch.** The run loads `distilbert-base-uncased` with `local_files_only=True`
  from the local hub cache (`~/.cache/huggingface/hub`). A fresh machine needs that model
  fetched first (about 256 MB from the hub); the code never does it. `HF_HUB_OFFLINE=1`
  covers the model hub only, not other downloads.
- Treat `data/` as untrusted input: it is its own directory, away from the scripts.

## Limits

- CPU only. DistilBERT is one seed, so the intervals cover test-sample noise, not
  seed-to-seed training variance. The two neural rows below add a `seed_spread`
  (`--seeds`, default 3) for that.
- Two more rows, `neural_bag` (mean embedding bag) and `neural_gru` (GRU over packed
  sequences), from scratch with no pretrained vectors (`ml/deep/text_neural.py`). Their
  vocabulary comes from the fit rows only. TF-IDF is expected to hold or win on a corpus
  this size; the report prints the result either way and nothing is tuned toward them.
  `--probe` times the GRU per epoch and, if it would not fit the deadline, cuts epochs and
  then max length and prints `CUT: ...` (recorded in `meta.neural_cut`).
- One wall-clock deadline for the run (`--deadline-minutes`, default 70); training stops at
  the smaller of `--max-seconds` (3600) and the time left. A budget stop is `budget_stopped`,
  not a result.
- The learning check (amendments X2, X15): an encoder is `ok` only if it predicts at least
  half the classes and beats `max(majority-class macro-F1, 1/n_classes) + 0.10`. Otherwise
  `no_learning`.
- Dynamic int8 (`torch.ao`) on one encoder only; the latency table is batch 1 on this CPU.
- Not built: the order-line fallback source (the fetch succeeded, so it was not needed).

Outputs: `docs/summary.json` (the record), `docs/FINDINGS.md` (the plain reading).
