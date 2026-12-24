"""Resolve copier.yaml defaults with Copier itself, so no tool keeps a hand-copied table.

What this answers: for a given set of answers, what value does Copier give each named
question, including the hidden ones (`when: false`) whose defaults are Jinja expressions?

    resolve(["py_project_root", "lg_agent_dir"], {"project_name": "My Project"})

Nothing is rendered. Copier runs its question phase only, in pretend mode, against a lone
copy of copier.yaml and a new empty destination.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import warnings
from collections.abc import Iterable, Mapping
from pathlib import Path

COPIER_YAML = Path(__file__).resolve().parents[2] / "copier.yaml"


def _fail(message: str) -> SystemExit:
    # A check that cannot run must not pass: callers get a non-zero exit, never a
    # fallback table.
    print(f"copier_defaults: {message}", file=sys.stderr)
    return SystemExit(2)


def resolve(
    names: Iterable[str],
    answers: Mapping[str, object],
    *,
    copier_yaml: Path = COPIER_YAML,
) -> dict[str, str]:
    """Value Copier resolves for each of ``names`` when given ``answers``.

    Exits non-zero (SystemExit) when Copier cannot be imported, rejects the answers, or
    does not know one of the names.
    """
    wanted = list(names)
    values, _hidden = resolve_all(answers, copier_yaml=copier_yaml)
    missing = [name for name in wanted if name not in values]
    if missing:
        raise _fail(f"copier.yaml defines no question named: {', '.join(missing)}")
    return {name: str(values[name]) for name in wanted}


def resolve_all(
    answers: Mapping[str, object],
    *,
    copier_yaml: Path = COPIER_YAML,
) -> tuple[dict[str, object], frozenset[str]]:
    """Every question's raw value, in copier.yaml order, and the names Copier hides.

    A question is "asked" when its name is not in the second item. That set is Copier's
    own (`answers.hidden`), not a reading of `when:` done here. Copier's non-question
    keys (`_external_data`, `_src_path`, `make_secret`, `now`) are left out.

    Exits non-zero (SystemExit) when Copier cannot be imported or rejects the answers.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from copier import Worker
    except ImportError as exc:
        raise _fail(
            f"cannot import copier ({exc}). It is a dev dependency: run `uv sync`, and "
            "call this through uv (`uv run python ...`), not bare python3."
        ) from exc

    # Two new temp dirs, never the working directory. The source holds copier.yaml alone,
    # so the result does not depend on git state. The destination is empty because
    # copier.yaml loads `design.yaml` relative to it (_external_data), and a stray one
    # would change the defaults.
    with tempfile.TemporaryDirectory(prefix="copier_defaults_") as tmp:
        src, dst = Path(tmp) / "src", Path(tmp) / "dst"
        src.mkdir()
        dst.mkdir()
        shutil.copy(copier_yaml, src / "copier.yaml")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with Worker(
                    src_path=str(src),
                    dst_path=dst,
                    data=dict(answers),
                    defaults=True,
                    pretend=True,
                    unsafe=True,
                    quiet=True,
                ) as worker:
                    # Private in Copier 9: the question phase without the render. The
                    # dependency is pinned <10 because of this call.
                    worker._ask()
                    combined = dict(worker.answers.combined)
                    hidden = frozenset(worker.answers.hidden)
                    questions = list(worker.template.questions_data)
        except Exception as exc:
            raise _fail(f"copier could not resolve {copier_yaml}: {exc}") from exc

    values = {name: combined[name] for name in questions if name in combined}
    return values, hidden & values.keys()
