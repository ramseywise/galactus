"""Serving edge — the seam where a fitted model meets a request.

Deliberately thin, and deliberately not a web framework. Per naming.md §1 rule 1,
`api/` never holds business logic: this module loads an artifact, applies the
`ThresholdPolicy` that `calibration/` produced, and returns a decision. Choosing
the threshold is not its job; neither is fitting anything.

The concrete transports (`batch.score_partition`, `online.create_app`) wrap
`ScoringService` rather than reimplementing it, so the decision logic is testable
without standing up a server. It is the only place `predict_proba` is called for
serving, and it calls the skew guard (`guard.check_frame`) first, so neither
transport can score a frame the guard has not seen. Deployment itself — Docker, Elastic Beanstalk, the
AWS arc — is a later phase; this is the seam it will attach to.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from ml.api.guard import check_frame, stored_contract
from ml.config import settings
from ml.persistence import ModelMetadata, load_model
from ml.schemas import ThresholdPolicy


@dataclass(frozen=True)
class Decision:
    """One scored row: the probability, the decision, and the point that made it.

    `decision` is `"flag"` or `"pass"` when an operating point exists and `"none"`
    when it does not, so "no decision was made" cannot be read as "not flagged".
    Carries `threshold` so a logged decision stays interpretable after the policy
    changes. `calibrated` says whether the probability is calibrated; it is `False`
    unless the served pipeline itself is calibrated.
    """

    probability: float
    decision: Literal["flag", "pass", "none"]
    threshold: float | None
    model_version: str
    calibrated: bool = False


class ScoringService:
    """The guarded scoring core: guard, then `predict_proba`, then the policy."""

    def __init__(
        self,
        estimator: Any,
        metadata: ModelMetadata,
        policy: ThresholdPolicy | None = None,
        *,
        calibrated: bool = False,
    ):
        selected = policy.selected if policy is not None else None
        recorded = metadata.threshold
        if selected is not None and recorded is not None and selected.threshold != recorded:
            raise ValueError(
                f"the policy threshold {selected.threshold} differs from the {recorded} "
                "recorded in the model sidecar; refusing to serve a threshold the model "
                "was not saved with."
            )
        self.estimator = estimator
        self.metadata = metadata
        self.policy = policy
        self.calibrated = calibrated
        self._threshold = selected.threshold if selected is not None else recorded
        # The version comes from the artifact, never from settings.model_version.
        self.model_version = metadata.version

    @classmethod
    def from_artifact(
        cls, path: Path | str, policy: ThresholdPolicy | None = None, *, calibrated: bool = False
    ) -> ScoringService:
        estimator, metadata = load_model(path)
        stored_contract(metadata)  # an artifact without a contract cannot be served
        return cls(estimator, metadata, policy, calibrated=calibrated)

    @property
    def threshold(self) -> float | None:
        """`None` when no operating point was chosen; the reply then carries
        the probability only."""
        return self._threshold

    def score_frame(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Guard, then probabilities, as the feature frame's index aligned to a column."""
        if not hasattr(self.estimator, "predict_proba"):
            raise TypeError(
                f"{type(self.estimator).__name__} has no predict_proba; a "
                "threshold cannot be applied to hard labels."
            )
        features = check_frame(frame, self.metadata)
        probabilities = self.estimator.predict_proba(features)[:, 1]
        return pd.DataFrame({"probability": probabilities}, index=features.index)

    def score(self, frame: pd.DataFrame) -> list[Decision]:
        """Score a frame. The guard raises `SchemaMismatchError` before any
        probability is computed; a NaN probability raises rather than reading as "pass"."""
        out = []
        for p in self.score_frame(frame)["probability"]:
            if math.isnan(p):
                raise ValueError("the model produced a NaN probability; refusing to decide.")
            if self.threshold is None:
                decision = "none"
            else:
                decision = "flag" if p >= self.threshold else "pass"
            out.append(
                Decision(
                    probability=float(p),
                    decision=decision,
                    threshold=self.threshold,
                    model_version=self.model_version,
                    calibrated=self.calibrated,
                )
            )
        return out


def artifact_path(name: str = "model.joblib", version: str | None = None) -> Path:
    """Where a versioned artifact lives, per `config.settings`.

    Centralised so training, serving, and monitoring resolve the same path rather
    than three hardcoded strings that drift apart.
    """
    base = settings.artifact_dir / (version or settings.model_version)
    return base / name
