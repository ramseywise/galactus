"""The one place in this repository that imports Copier's Python API.

Why it exists: the tools here need Copier's question phase without a render (what does
each question resolve to, and which questions does Copier hide?). Copier 9 has no public
call for that, so this module uses two private ones, `copier._main.Worker` and
`Worker._ask()`. Keeping them behind `ask()` means a Copier upgrade can break one file,
and says so in one line, in place of a traceback in whichever tool ran first.

    phase = ask(src_dir, dst_dir, {"project_name": "My Project"})
    phase.values["py_project_root"], "py_project_root" in phase.hidden

Three errors, all `CopierApiError`:

- `CopierUnavailableError`: Copier is not importable (it is a dev dependency).
- `CopierUnsupportedError`: the installed version is outside `SUPPORTED`, or the private
  members this module calls are gone. Raised before any question is resolved.
- `CopierRejectedError`: Copier ran and refused the template or the answers.

`tests/test_copier_api.py` pins the behaviour the tools rely on, and fails on any other
`import copier` under `tools/` or `src/`. The `copier` command line (renders) is a
separate dependency and is not covered here.
"""

from __future__ import annotations

import importlib.metadata
import warnings
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Inclusive lower bound, exclusive upper bound, as (major, minor). The range the contract
# tests have run on; it matches the `copier>=9.19,<10` pin in pyproject.toml.
SUPPORTED: tuple[tuple[int, int], tuple[int, int]] = ((9, 19), (10, 0))


class CopierApiError(Exception):
    """Copier's question phase could not be run or did not accept its input."""


class CopierUnavailableError(CopierApiError):
    """Copier cannot be imported."""


class CopierUnsupportedError(CopierApiError):
    """The installed Copier is not one this module was tested against."""


class CopierRejectedError(CopierApiError):
    """Copier refused the template or the answers."""


@dataclass(frozen=True)
class QuestionPhase:
    """What Copier resolved, with nothing rendered.

    ``values`` holds every question copier.yaml declares, in its order, and none of
    Copier's own keys (`_src_path`, `now`, `make_secret`, ...). ``hidden`` is Copier's own
    set of questions it would not ask (`when:` false), limited to names in ``values``.
    """

    values: dict[str, Any]
    hidden: frozenset[str]


def supported_range() -> str:
    (lo_major, lo_minor), (hi_major, _hi_minor) = SUPPORTED
    return f">={lo_major}.{lo_minor},<{hi_major}"


def installed_version() -> str:
    try:
        return importlib.metadata.version("copier")
    except importlib.metadata.PackageNotFoundError as exc:
        raise CopierUnavailableError(f"copier is not installed ({exc})") from exc


def check_version(version: str) -> None:
    """Raise `CopierUnsupportedError` unless `version` is inside `SUPPORTED`."""
    try:
        major, minor = (int(part) for part in version.split(".")[:2])
    except ValueError as exc:
        raise CopierUnsupportedError(f"cannot read the copier version {version!r}") from exc
    lo, hi = SUPPORTED
    if not lo <= (major, minor) < hi:
        raise CopierUnsupportedError(
            f"copier {version} is outside the range these tools were tested on "
            f"({supported_range()}); see tools/template/copier_api.py"
        )


def worker_class() -> type:
    """Copier's Worker, after the version and the private members have been checked."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from copier._main import Worker
    except ImportError as exc:
        raise CopierUnavailableError(f"cannot import copier ({exc})") from exc
    version = installed_version()
    check_version(version)
    if not hasattr(Worker, "_ask"):
        raise CopierUnsupportedError(
            f"copier {version} has no Worker._ask; tools/template/copier_api.py needs "
            "updating for this version"
        )
    return Worker


def ask(src: Path, dst: Path, answers: Mapping[str, object]) -> QuestionPhase:
    """Run Copier's question phase on the template at ``src`` for destination ``dst``.

    Defaults are taken for every question not in ``answers``; nothing is written to
    ``dst``. Copier reads files relative to ``dst`` that copier.yaml names as external
    data, so what is in ``dst`` can change the result.
    """
    worker_cls = worker_class()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with worker_cls(
                src_path=str(src),
                dst_path=Path(dst),
                data=dict(answers),
                defaults=True,
                pretend=True,
                unsafe=True,
                quiet=True,
            ) as worker:
                worker._ask()
                combined = dict(worker.answers.combined)
                hidden = frozenset(worker.answers.hidden)
                questions = list(worker.template.questions_data)
    except ImportError as exc:
        raise CopierUnavailableError(f"cannot import copier ({exc})") from exc
    except AttributeError as exc:
        # A private member moved under us: an upgrade problem, not a bad answer.
        raise CopierUnsupportedError(
            f"copier {installed_version()} no longer has what the question phase needs "
            f"({exc}); tools/template/copier_api.py needs updating for this version"
        ) from exc
    except Exception as exc:
        raise CopierRejectedError(str(exc) or type(exc).__name__) from exc
    values = {name: combined[name] for name in questions if name in combined}
    return QuestionPhase(values=values, hidden=hidden & values.keys())
