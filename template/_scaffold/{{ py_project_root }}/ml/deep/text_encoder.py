"""A fine-tuned transformer text classifier with a wall-clock budget, and its int8 copy.

Text in (`list[str]`), class probabilities out. It is not in the tabular model registry:
that registry feeds numeric frames. Rules that keep a comparison honest:

- It never fetches. The checkpoint loads with `local_files_only=True`; a name that is not
  on disk raises. `HF_HUB_OFFLINE=1` covers the model hub only, not other downloads.
- CPU only, written as a literal, so a same-seed rerun is exact.
- The validation rows come from the rows `fit` was given; `train_idx_` and `val_idx_`
  are positions in them.
- A budget stop is not a result. `classify_fit` maps a fitted estimator to a status:
  stopped before any validation pass is an error, stopped after one is `budget_stopped`.
"""

from __future__ import annotations

import copy
import io
import resource
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import torch
from sklearn.base import BaseEstimator, ClassifierMixin
from tokenizers import Tokenizer, models, normalizers, pre_tokenizers, processors
from torch import nn
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    DistilBertConfig,
    DistilBertForSequenceClassification,
    DistilBertTokenizerFast,
)

from ml.text.baseline import train_val_split
from ml.text.compare import macro_f1

GIB = 1024**3


def maxrss_bytes(raw: int, platform: str | None = None) -> int:
    """`ru_maxrss` is bytes on darwin and KiB on Linux."""
    return int(raw) if (platform or sys.platform) == "darwin" else int(raw) * 1024


def _current_rss() -> int:
    return maxrss_bytes(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


class TorchTextClassifier(ClassifierMixin, BaseEstimator):
    """Fine-tunes `AutoModelForSequenceClassification` on a list of texts.

    `__init__` stores its arguments unmodified so `sklearn.clone` rebuilds it.
    """

    def __init__(
        self,
        model_source: str = "distilbert-base-uncased",
        max_length: int = 64,
        epochs: int = 3,
        batch_size: int = 16,
        lr: float = 5e-5,
        weight_decay: float = 0.01,
        val_fraction: float = 0.1,
        patience: int = 1,
        max_seconds: float = 3600.0,
        max_steps: int | None = None,
        max_rss_gib: float = 6.0,
        random_state: int = 42,
    ):
        self.model_source = model_source
        self.max_length = max_length
        self.epochs = epochs
        self.batch_size = batch_size
        self.lr = lr
        self.weight_decay = weight_decay
        self.val_fraction = val_fraction
        self.patience = patience
        self.max_seconds = max_seconds
        self.max_steps = max_steps
        self.max_rss_gib = max_rss_gib
        self.random_state = random_state

    # ── helpers ──────────────────────────────────────────────────────────────

    def _encode(self, texts: Sequence[str]) -> dict[str, torch.Tensor]:
        return self.tokenizer_(
            list(texts),
            truncation=True,
            max_length=self.max_length,
            padding=True,
            return_tensors="pt",
        )

    def _val_macro_f1(self, texts: Sequence[str], y_idx: np.ndarray) -> float:
        pred = self.predict_proba(texts).argmax(axis=1)
        return macro_f1(y_idx, pred, len(self.classes_))

    # ── fit ──────────────────────────────────────────────────────────────────

    def fit(self, X: Sequence[str], y: Sequence[Any]) -> TorchTextClassifier:
        texts = list(X)
        self.classes_, y_idx = np.unique(np.asarray(y), return_inverse=True)
        device = torch.device("cpu")
        torch.manual_seed(self.random_state)
        self.tokenizer_ = AutoTokenizer.from_pretrained(self.model_source, local_files_only=True)
        self.model_ = AutoModelForSequenceClassification.from_pretrained(
            self.model_source, num_labels=len(self.classes_), local_files_only=True
        ).to(device)

        self.train_idx_, self.val_idx_ = train_val_split(
            y_idx, self.val_fraction, self.random_state
        )
        tr_texts = [texts[i] for i in self.train_idx_]
        tr_y = torch.as_tensor(y_idx[self.train_idx_])
        va_texts = [texts[i] for i in self.val_idx_]
        va_y = y_idx[self.val_idx_]
        self.n_train_ = len(tr_texts)

        n_steps_epoch = max(1, -(-len(tr_texts) // self.batch_size))
        total_steps = n_steps_epoch * self.epochs
        opt = torch.optim.AdamW(
            self.model_.parameters(), lr=self.lr, weight_decay=self.weight_decay
        )
        sched = torch.optim.lr_scheduler.LambdaLR(
            opt, lambda s: max(0.0, 1.0 - s / max(1, total_steps))
        )
        gen = torch.Generator().manual_seed(self.random_state)

        self.history_: list[dict[str, float]] = []
        self.step_seconds_: list[float] = []
        self.steps_ = 0
        self.n_validations_ = 0
        self.stopped_by_budget_ = False
        self.error_reason_: str | None = None
        self.first_loss_: float | None = None
        self.last_loss_: float | None = None
        best_f1, best_state, bad = -1.0, None, 0
        t0 = time.monotonic()
        stop = False

        for epoch in range(self.epochs):
            self.model_.train()
            order = torch.randperm(len(tr_texts), generator=gen).tolist()
            losses = []
            for s in range(0, len(order), self.batch_size):
                if time.monotonic() - t0 >= self.max_seconds:
                    self.stopped_by_budget_, stop = True, True
                    break
                step_start = time.monotonic()
                batch = order[s : s + self.batch_size]
                enc = self._encode([tr_texts[i] for i in batch])
                out = self.model_(**enc, labels=tr_y[batch])
                opt.zero_grad()
                out.loss.backward()
                opt.step()
                sched.step()
                losses.append(float(out.loss))
                self.steps_ += 1
                self.step_seconds_.append(time.monotonic() - step_start)
                if self.max_steps is not None and self.steps_ >= self.max_steps:
                    stop = True
                    break
            if losses:
                mean_loss = float(np.mean(losses))
                self.first_loss_ = mean_loss if self.first_loss_ is None else self.first_loss_
                self.last_loss_ = mean_loss
            if stop:
                break
            f1 = self._val_macro_f1(va_texts, va_y)
            self.n_validations_ += 1
            self.history_.append(
                {"epoch": epoch, "train_loss": self.last_loss_ or 0.0, "val_macro_f1": f1}
            )
            if _current_rss() > self.max_rss_gib * GIB:
                self.error_reason_ = f"rss over {self.max_rss_gib:g} GiB"
                break
            if f1 > best_f1:
                best_f1, bad = f1, 0
                best_state = copy.deepcopy(self.model_.state_dict())
            else:
                bad += 1
                if bad > self.patience:
                    break
        # "best weights" exist only once a validation pass has run.
        if best_state is not None:
            self.model_.load_state_dict(best_state)
        self.best_val_macro_f1_ = best_f1 if best_state is not None else None
        self.fit_seconds_ = time.monotonic() - t0
        self.model_.eval()
        return self

    # ── predict ──────────────────────────────────────────────────────────────

    def predict_proba(self, X: Sequence[str], batch_size: int = 64) -> np.ndarray:
        texts = list(X)
        self.model_.eval()
        out = []
        with torch.no_grad():
            for s in range(0, len(texts), batch_size):
                logits = self.model_(**self._encode(texts[s : s + batch_size])).logits
                out.append(torch.softmax(logits.float(), dim=-1).numpy())
        return np.concatenate(out) if out else np.empty((0, len(self.classes_)))

    def predict(self, X: Sequence[str]) -> np.ndarray:
        return self.classes_[self.predict_proba(X).argmax(axis=1)]


def classify_fit(est: TorchTextClassifier) -> tuple[str, str | None]:
    """Status and reason for a fitted estimator (amendment X1; X10 for memory)."""
    if est.error_reason_:
        return "error", est.error_reason_
    if est.stopped_by_budget_ and est.n_validations_ == 0:
        return "error", "budget before first validation"
    if est.stopped_by_budget_:
        return (
            "budget_stopped",
            f"stopped by the {est.max_seconds:g}s training budget after {est.steps_} steps",
        )
    return "ok", None


def probe_step_seconds(
    X: Sequence[str], y: Sequence[Any], n_steps: int = 20, **kwargs: Any
) -> float:
    """Median seconds per real training step on the first rows, to size a run."""
    est = TorchTextClassifier(epochs=1, max_steps=n_steps, max_seconds=float("inf"), **kwargs)
    est.fit(X, y)
    return float(np.median(est.step_seconds_))


# ── dynamic int8 and latency ─────────────────────────────────────────────────


def _select_quant_engine() -> str:
    """Pick a supported quantised kernel engine when none is set (arm64 builds start at 'none')."""
    qb = torch.backends.quantized
    if qb.engine in (None, "none"):
        usable = [e for e in qb.supported_engines if e != "none"]
        if usable:
            qb.engine = usable[0]
    return str(qb.engine)


class QuantizedEncoder:
    """A dynamic-int8 copy of a fitted encoder; `status == "error"` when it could not be made."""

    def __init__(self, source: TorchTextClassifier):
        self.classes_ = source.classes_
        self.status = "ok"
        self.reason: str | None = None
        self.model_: nn.Module | None = None
        self._source = source
        try:
            _select_quant_engine()
            copied = copy.deepcopy(source.model_).eval()
            self.model_ = torch.ao.quantization.quantize_dynamic(
                copied, {nn.Linear}, dtype=torch.qint8
            )
        except Exception as exc:  # noqa: BLE001 - encoder load failure is recorded as status=error, not raised
            self.status = "error"
            self.reason = f"{type(exc).__name__}: {exc}"

    def predict_proba(self, X: Sequence[str], batch_size: int = 64) -> np.ndarray:
        if self.model_ is None:
            raise RuntimeError(f"no int8 model: {self.reason}")
        texts = list(X)
        src = self._source
        out = []
        with torch.no_grad():
            for s in range(0, len(texts), batch_size):
                logits = self.model_(**src._encode(texts[s : s + batch_size])).logits
                out.append(torch.softmax(logits.float(), dim=-1).numpy())
        return np.concatenate(out)

    def predict(self, X: Sequence[str]) -> np.ndarray:
        return self.classes_[self.predict_proba(X).argmax(axis=1)]


def quantize_dynamic_int8(estimator: TorchTextClassifier) -> QuantizedEncoder:
    """Deep-copy the fitted model and quantise its Linear layers to int8."""
    return QuantizedEncoder(estimator)


def count_modules(model: nn.Module, cls: type) -> int:
    return sum(isinstance(m, cls) for m in model.modules())


def state_dict_bytes(model: nn.Module) -> int:
    """Size of the saved `state_dict`, serialised in memory."""
    buf = io.BytesIO()
    torch.save(model.state_dict(), buf)
    return buf.getbuffer().nbytes


def latency_table(
    estimators: Mapping[str, Any],
    texts: Sequence[str],
    n: int = 200,
    warmup: int = 10,
    deadline: Any = None,
) -> dict[str, dict[str, Any]]:
    """Batch-1 `predict_proba` latency (median, p95, ms) and state size, per variant.

    A variant that errored gets an error row with no numbers; a variant that would
    start after `deadline` (anything with `.expired()`) is skipped.
    """
    rows: dict[str, dict[str, Any]] = {}
    for name, est in estimators.items():
        if getattr(est, "status", "ok") == "error":
            rows[name] = {"status": "error", "reason": getattr(est, "reason", None) or "unknown"}
            continue
        if deadline is not None and deadline.expired():
            rows[name] = {"status": "skipped", "reason": "deadline"}
            continue
        for i in range(warmup):
            est.predict_proba([texts[i % len(texts)]])
        times = []
        for i in range(n):
            if deadline is not None and deadline.expired():
                break
            t = time.perf_counter()
            est.predict_proba([texts[i % len(texts)]])
            times.append((time.perf_counter() - t) * 1000.0)
        if not times:
            rows[name] = {"status": "skipped", "reason": "deadline"}
            continue
        row: dict[str, Any] = {
            "status": "ok",
            "n": len(times),
            "median_ms": float(np.median(times)),
            "p95_ms": float(np.percentile(times, 95)),
        }
        model = getattr(est, "model_", None)
        if isinstance(model, nn.Module):
            row["state_dict_mb"] = state_dict_bytes(model) / 1e6
        rows[name] = row
    return rows


# ── tiny checkpoint, for tests and the dry run ───────────────────────────────


def write_tiny_checkpoint(path: str | Path, words: Sequence[str], n_labels: int = 3) -> str:
    """Save a 2-layer random-init DistilBERT and a word-level vocab; returns the path.

    Lets tests and the dry run exercise the real code path with no hub access.
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    vocab = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]", *sorted({w.lower() for w in words})]
    wp = Tokenizer(models.WordPiece({w: i for i, w in enumerate(vocab)}, unk_token="[UNK]"))
    wp.normalizer = normalizers.BertNormalizer(lowercase=True)
    wp.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    wp.post_processor = processors.TemplateProcessing(
        single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 2), ("[SEP]", 3)]
    )
    tok = DistilBertTokenizerFast(
        tokenizer_object=wp,
        unk_token="[UNK]",
        pad_token="[PAD]",
        cls_token="[CLS]",
        sep_token="[SEP]",
        mask_token="[MASK]",
    )
    tok.save_pretrained(path)
    cfg = DistilBertConfig(
        vocab_size=len(vocab),
        n_layers=2,
        n_heads=2,
        dim=32,
        hidden_dim=64,
        max_position_embeddings=64,
        num_labels=n_labels,
    )
    torch.manual_seed(0)
    DistilBertForSequenceClassification(cfg).save_pretrained(path)
    return str(path)
