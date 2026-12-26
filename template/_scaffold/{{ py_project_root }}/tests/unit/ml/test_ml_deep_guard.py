"""The import guard for `ml.deep`: a missing capability is a skip, anything else an error.

No torch import at the top of this file: it has to collect, and its non-torch tests
run, in a render that has no `ml/deep` and no torch.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import types

import pytest
from sklearn.datasets import load_breast_cancer

from ml.selection import registry
from ml.selection.registry import _importable, _optional_import, get_models
from ml.workflows import run_classification


@pytest.fixture(autouse=True)
def _fresh_import_cache():
    _importable.cache_clear()
    yield
    _importable.cache_clear()


@pytest.fixture(scope="module")
def cancer_frame():
    frame = load_breast_cancer(as_frame=True).frame.copy()
    return frame.rename(columns={"target": "malignant"})


def _require_mlp():
    """Skip only when the capability is absent; an error from the import propagates."""
    reason = _optional_import("ml.deep.torch_mlp")
    if reason is not None:
        pytest.skip(reason)


def _require_deep_rendered():
    """The torch-hidden tests need `ml/deep` on the path; a render without it skips them."""
    if importlib.util.find_spec("ml.deep") is None:
        pytest.skip("ml/deep not rendered (include_deep_learning is off)")


def _forget_deep(monkeypatch):
    for name in ("ml.deep.torch_mlp", "ml.deep"):
        monkeypatch.delitem(sys.modules, name, raising=False)


def _break_deep_import(monkeypatch, exc: Exception) -> None:
    """Make importing `ml.deep.*` raise `exc`; every other import is untouched."""
    real = registry.importlib.import_module

    def patched(name, *args, **kwargs):
        if name.startswith("ml.deep"):
            raise exc
        return real(name, *args, **kwargs)

    monkeypatch.setattr(registry.importlib, "import_module", patched)


def test_toolkit_imports_and_mlp_skips_when_torch_is_hidden(monkeypatch, caplog):
    _require_deep_rendered()
    monkeypatch.setitem(sys.modules, "torch", None)
    _forget_deep(monkeypatch)
    skipped: dict[str, str] = {}
    with caplog.at_level(logging.WARNING):
        models = get_models(family="classification", output="binary", skipped=skipped)
    assert "mlp" not in models
    assert {"logistic", "random_forest"} <= set(models)
    assert skipped["mlp"] == "skipped: torch not installed"
    assert any("mlp" in record.getMessage() for record in caplog.records)


def test_mlp_skips_when_ml_deep_is_not_rendered(monkeypatch):
    monkeypatch.setitem(sys.modules, "ml.deep", None)
    skipped: dict[str, str] = {}
    models = get_models(family="classification", output="binary", skipped=skipped)
    assert "mlp" not in models
    assert skipped["mlp"] == "skipped: capability not rendered"


def test_none_entry_for_ml_deep_is_a_skip(monkeypatch):
    monkeypatch.setitem(sys.modules, "ml.deep", None)
    assert _optional_import("ml.deep.torch_mlp") == "capability not rendered"


def test_missing_torch_is_a_skip(monkeypatch):
    _require_deep_rendered()
    monkeypatch.setitem(sys.modules, "torch", None)
    _forget_deep(monkeypatch)
    assert _optional_import("ml.deep.torch_mlp") == "torch not installed"


def test_mlp_present_when_the_capability_is_importable():
    _require_mlp()
    models = get_models(family="classification", output="binary")
    assert "mlp" in models
    seeded = get_models(family="classification", output="binary", random_state=7)
    assert seeded["mlp"].get_params()["random_state"] == 7


def test_broken_torch_import_is_an_error_not_a_skip(monkeypatch):
    """Both specs present, but the import raises: that is an error with its reason."""
    _require_mlp()
    _forget_deep(monkeypatch)

    _break_deep_import(monkeypatch, RuntimeError("torch native library failed to load"))
    with pytest.raises(RuntimeError, match="failed to load"):
        _optional_import("ml.deep.torch_mlp")
    skipped: dict[str, str] = {}
    models = get_models(family="classification", output="binary", skipped=skipped)
    assert "mlp" not in models
    assert skipped["mlp"].startswith("error: RuntimeError")


def test_mlp_skips_when_the_import_raises_runtime_error(monkeypatch):
    """Same case as above, seen from the summary's side: never recorded as `skipped:`."""
    _require_mlp()
    _forget_deep(monkeypatch)
    _break_deep_import(monkeypatch, RuntimeError("broken"))
    skipped: dict[str, str] = {}
    get_models(family="classification", output="binary", skipped=skipped)
    assert not skipped["mlp"].startswith("skipped:")


def test_other_missing_module_is_an_error(monkeypatch):
    _require_mlp()
    _forget_deep(monkeypatch)

    _break_deep_import(
        monkeypatch,
        ModuleNotFoundError("No module named 'somewhere_else'", name="somewhere_else"),
    )
    with pytest.raises(ModuleNotFoundError):
        _optional_import("ml.deep.torch_mlp")


def test_rendered_ml_deep_with_a_missing_file_is_an_error(monkeypatch, tmp_path):
    """A rendered `ml.deep` whose `torch_mlp.py` imports a sibling that is not there."""
    _require_mlp()
    package = tmp_path / "ml_deep_pkg" / "deep"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "torch_mlp.py").write_text("from ml.deep import not_a_file\n")
    import ml

    monkeypatch.setattr(ml, "__path__", [*ml.__path__])
    _forget_deep(monkeypatch)
    monkeypatch.setitem(sys.modules, "ml.deep", types.ModuleType("ml.deep"))
    sys.modules["ml.deep"].__path__ = [str(package)]  # type: ignore[attr-defined]
    sys.modules["ml.deep"].__spec__ = importlib_spec(package)  # type: ignore[attr-defined]
    skipped: dict[str, str] = {}
    models = get_models(family="classification", output="binary", skipped=skipped)
    assert "mlp" not in models
    assert skipped["mlp"].startswith("error:")


def importlib_spec(package):
    import importlib.machinery

    return importlib.machinery.ModuleSpec("ml.deep", None, is_package=True)


def test_mlp_runs_through_run_classification(cancer_frame):
    _require_mlp()
    result = run_classification(
        cancer_frame,
        target="malignant",
        models=["logistic", "mlp"],
        calibrate=True,
        n_splits=3,
    )
    assert "mlp" not in result.skipped
    mlp = next(model for model in result.models if model.name == "mlp")
    assert 0.0 <= mlp.metrics.roc_auc <= 1.0
    assert 0.0 <= mlp.metrics.brier <= 1.0
    assert mlp.calibration is not None  # `_calibrate` swallows errors; absence would mean it did


def test_skipped_mlp_is_recorded_with_its_reason(cancer_frame, monkeypatch):
    monkeypatch.setitem(sys.modules, "ml.deep", None)
    result = run_classification(
        cancer_frame, target="malignant", models=["logistic", "mlp"], calibrate=False, n_splits=3
    )
    assert result.skipped["mlp"] == "skipped: capability not rendered"
    assert all(model.name != "mlp" for model in result.models)
