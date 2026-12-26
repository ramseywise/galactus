"""Locate the template files this run uses and load them by path.

The template root goes onto ``sys.path`` here, so ``core.research`` resolves with no help from
pytest's ``pythonpath``. The graph, the price table and the trajectory grader live in directories
whose names contain template placeholders, so they are loaded by file path and registered in
``sys.modules`` under fixed names. A missing file fails with a message that names it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[5]
TEMPLATE_ROOT = REPO / "template" / "_scaffold" / "{{ py_project_root }}"
AI_ROOT = TEMPLATE_ROOT / "{{ ai_source_root }}"
GRAPH_FILE = AI_ROOT / "agents" / "deep_research" / "graph.py"
PRICING_FILE = AI_ROOT / "observability" / "pricing.py"
TRAJECTORY_FILE = TEMPLATE_ROOT / "{{ eval_root }}" / "agent" / "trajectory.py"
CORPUS_DIR = REPO / "runs" / "ai" / "deep-research" / "fixtures" / "corpus"


class TemplateFileMissingError(RuntimeError):
    """A template file this run needs is not where it was expected."""


def ensure_template_root() -> None:
    if not TEMPLATE_ROOT.is_dir():
        raise TemplateFileMissingError(f"template root not found: {TEMPLATE_ROOT}")
    root = str(TEMPLATE_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def load_by_path(name: str, file: Path) -> ModuleType:
    """Load ``file`` as module ``name`` once; later calls return the registered module."""
    if name in sys.modules:
        return sys.modules[name]
    ensure_template_root()
    if not file.is_file():
        raise TemplateFileMissingError(f"template file not found: {file}")
    spec = importlib.util.spec_from_file_location(name, file)
    if spec is None or spec.loader is None:
        raise TemplateFileMissingError(f"cannot load template file: {file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # before exec: dataclasses look the module up by name
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def graph_module() -> ModuleType:
    return load_by_path("dr_template_graph", GRAPH_FILE)


def pricing_module() -> ModuleType:
    return load_by_path("dr_template_pricing", PRICING_FILE)


def trajectory_module() -> ModuleType:
    return load_by_path("dr_template_trajectory", TRAJECTORY_FILE)


ensure_template_root()
