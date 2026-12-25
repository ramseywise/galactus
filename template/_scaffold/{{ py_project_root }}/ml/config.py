"""Runtime knobs for the ML stages — one place, overridable by env.

Every value here was previously a module-level constant duplicated across the
tree (`RANDOM_STATE = 42` appeared in five modules, `BASELINE_TOLERANCE` and
`DEFAULT_ISOTONIC_MIN_SAMPLES` in one each). A constant in a module is not
swappable: changing the seed for one run meant editing source. Same
`BaseSettings` + `SettingsConfigDict(env_file=".env")` convention as the AI
side's `observability/settings.py` and `integrations/settings.py`.

`model_version` plus `artifact_dir` is the versioned-artifact seam — a run writes
to `{artifact_dir}/{model_version}/` so two runs do not overwrite each other.

The stage modules keep their existing constants as defaults so nothing that
imports them breaks; those constants now read from here, and a caller that wants
a different value sets the env var or passes the argument explicitly.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class MLSettings(BaseSettings):
    """Env-overridable settings for the ML stages. Prefix `ML_` so these never
    collide with the AI side's settings in a project that renders both."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="ML_",
        extra="ignore",
        hide_input_in_errors=True,
        protected_namespaces=(),
    )

    # ── reproducibility ──────────────────────────────────────────────────────
    random_seed: int = 42
    """Threaded into every estimator factory and every splitter."""

    # ── splitting ────────────────────────────────────────────────────────────
    n_splits: int = 5

    # ── model selection ──────────────────────────────────────────────────────
    model_registry_include: tuple[str, ...] = ()
    """Candidate allow-list. Empty means every available spec for the
    (family, output) pair. Baselines are appended regardless."""

    # ── sampling ─────────────────────────────────────────────────────────────
    sampling: Literal["none", "undersample", "oversample", "smote"] = "none"

    # ── calibration + thresholding ───────────────────────────────────────────
    calibration_method: Literal["auto", "sigmoid", "isotonic"] = "auto"
    """"auto" picks isotonic at or above isotonic_min_samples, else sigmoid."""
    isotonic_min_samples: int = 1000
    """Isotonic needs data to not overfit the reliability curve."""
    cost_fp: float = 1.0
    cost_fn: float = 1.0
    """Business inputs, not model outputs — which is why they live in config and
    are consumed only by calibration/, never by training/ (naming.md §3 rule 2)."""

    # ── evaluation ───────────────────────────────────────────────────────────
    baseline_tolerance: float = 0.01
    """A margin below this is reported as a tie, not a win. A strict `>` once
    reported a 0.0002 margin as beating the baseline."""

    # ── artifacts ────────────────────────────────────────────────────────────
    artifact_dir: Path = Path("data/models")
    """Gitignored. Under data/ because artifacts are never code (naming.md §2)."""
    model_version: str = "v0"

    @property
    def version_dir(self) -> Path:
        """Where this run's artifacts belong."""
        return self.artifact_dir / self.model_version

    def resolve_calibration(self, n_samples: int) -> Literal["sigmoid", "isotonic"]:
        """Concrete calibration method for a sample size, resolving "auto"."""
        if self.calibration_method != "auto":
            return self.calibration_method
        return "isotonic" if n_samples >= self.isotonic_min_samples else "sigmoid"


class ServeSettings(BaseSettings):
    """Settings for `ml.api.online`, read when the app is built, not at import.

    Prefix `ML_SERVE_`, and unlike `MLSettings` an unknown `ML_SERVE_*` key stops the
    app: a misspelled entry (`ML_SERVE_TOKN`) must not silently fall back to "no
    token". Pydantic's own `extra="forbid"` cannot do this here, because it would also
    reject every unrelated key in a shared `.env`; so the prefixed keys are checked
    by hand, and the error names the keys, never their values. A missing token or model
    path is not defaulted either; `create_app` refuses to start without a model path,
    and the route answers 503 without a token.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="ML_SERVE_",
        extra="ignore",
        hide_input_in_errors=True,
        protected_namespaces=(),
    )

    def __init__(self, **values: Any) -> None:
        known = {f"ML_SERVE_{name}".upper() for name in type(self).model_fields}
        present = {**dotenv_values(".env"), **os.environ}
        unknown = sorted(
            k for k in present if k.upper().startswith("ML_SERVE_") and k.upper() not in known
        )
        if unknown:
            raise ValueError(f"unknown serving setting(s): {unknown}; known: {sorted(known)}")
        super().__init__(**values)

    token: SecretStr | None = None
    """Bearer token for `POST /score`. Empty or whitespace counts as unset."""
    model_path: Path | None = None
    max_rows: int = 100
    max_body_bytes: int = 1_000_000

    @field_validator("max_rows", "max_body_bytes")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("serving caps must be positive")
        return value


class IngestSettings(BaseSettings):
    """Settings for `ml.ingest` readers, read when a reader is called, not at import.

    Prefix `ML_INGEST_`. As with `ServeSettings`, an unknown `ML_INGEST_*` key stops
    startup (a misspelled `ML_INGEST_DSN` must not fall back to "no database"), and the
    error names keys, never values. Nothing defaults to a path or a DSN: an unset or
    blank database DSN or watermark directory refuses (`IngestRefused`), because a check
    that cannot run must not widen access (contracts 3 and 6).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="ML_INGEST_",
        extra="ignore",
        hide_input_in_errors=True,
        protected_namespaces=(),
    )

    def __init__(self, **values: Any) -> None:
        known = {f"ML_INGEST_{name}".upper() for name in type(self).model_fields}
        present = {**dotenv_values(".env"), **os.environ}
        unknown = sorted(
            k for k in present if k.upper().startswith("ML_INGEST_") and k.upper() not in known
        )
        if unknown:
            raise ValueError(f"unknown ingest setting(s): {unknown}; known: {sorted(known)}")
        super().__init__(**values)

    max_bytes: int = 50_000_000
    """Cap on a file read, checked from `stat` before parsing."""
    watermark_dir: Path | None = None
    database_dsn: SecretStr | None = None
    """Database DSN. Empty or whitespace counts as unset."""

    @field_validator("max_bytes")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("max_bytes must be positive")
        return value

    def require_dsn(self) -> str:
        """The DSN, or `IngestRefused` when unset or blank. Never echoes the value."""
        from ml.ingest.readers import IngestRefused

        dsn = self.database_dsn.get_secret_value().strip() if self.database_dsn else ""
        if not dsn:
            raise IngestRefused("database DSN is not configured (ML_INGEST_DATABASE_DSN)")
        return dsn

    def require_watermark_dir(self) -> Path:
        """The watermark directory, or `IngestRefused` when unset."""
        from ml.ingest.readers import IngestRefused

        if self.watermark_dir is None or not str(self.watermark_dir).strip():
            raise IngestRefused("watermark directory is not configured (ML_INGEST_WATERMARK_DIR)")
        return self.watermark_dir


settings = MLSettings()
