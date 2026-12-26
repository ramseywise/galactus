"""Credit served two ways: one batch run and one online request, through the same guard.

`serve_credit` takes a saved model (`run.py` writes one), scores a frame as a partition
with `score_partition`, then sends the first row to the online endpoint in process and
returns both results. The served probability is the raw pipeline output: it is not
calibrated (`calibrated` is False in every reply), and no threshold is chosen, so every
decision is `"none"` until gate 1a gives a cost ratio.

The online call uses an ephemeral token made for this process. A deployed endpoint takes
its token from `ML_SERVE_TOKEN`.

Run:  uv run python runs/ml/credit/src/serve.py     (dry-run frame; writes to a temp dir)
"""

from __future__ import annotations

import json
import secrets
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
_TOOLKIT = _ROOT / "template" / "_scaffold" / "{{ py_project_root }}"
for _p in (str(_ROOT), str(_TOOLKIT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd  # noqa: E402
from ml.api.batch import score_partition  # noqa: E402
from ml.api.online import create_app  # noqa: E402
from ml.api.predict import ScoringService  # noqa: E402


def serve_credit(
    model_path: Path | str, frame: pd.DataFrame, out_dir: Path | str, partition: str
) -> dict:
    """One batch run over `frame` and one online request for its first row."""
    from fastapi.testclient import TestClient

    service = ScoringService.from_artifact(model_path)
    scores = score_partition(frame, service=service, out_dir=out_dir, partition=partition)

    app = create_app(model_path)
    token = secrets.token_urlsafe(16)
    app.state.serve_token = token
    row = json.loads(frame.iloc[[0]].to_json(orient="records"))
    reply = TestClient(app).post(
        "/score", json={"rows": row}, headers={"Authorization": f"Bearer {token}"}
    )
    return {"batch": scores, "online_status": reply.status_code, "online": reply.json()}


def main() -> dict:
    import run as credit_run  # the sibling run script; sets up its own paths

    from credit_frame import TARGET

    written = credit_run.main(["--dry-run"])
    model_path = written.parent / "model" / "model.joblib"
    frame = credit_run.prepare_frame(credit_run.credit_synthetic.raw_frame(credit_run.RANDOM_STATE))
    out = serve_credit(
        model_path,
        frame.drop(columns=[TARGET]),
        Path(tempfile.mkdtemp(prefix="credit-serve-")),
        "demo",
    )
    print(json.dumps({k: str(v) if k == "batch" else v for k, v in out.items()}, indent=1))
    return out


if __name__ == "__main__":
    main()
