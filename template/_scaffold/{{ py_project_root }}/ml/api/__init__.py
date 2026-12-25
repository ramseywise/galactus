"""Serving edge for the ML side: one guard, one scoring core, two thin transports.

Holds no business logic and fits nothing (naming.md §1 rule 1). `guard.check_frame`
decides whether a frame may be scored, `ScoringService` is the only caller of
`predict_proba`, and `batch.score_partition` and `online.create_app` wrap it.
`online` is not imported here, so a project that never serves over HTTP never
imports FastAPI through this package.
"""

from __future__ import annotations

from ml.api.guard import ArtifactContractMissingError, check_frame
from ml.api.predict import Decision, ScoringService, artifact_path

__all__ = [
    "ArtifactContractMissingError",
    "Decision",
    "ScoringService",
    "artifact_path",
    "check_frame",
]
