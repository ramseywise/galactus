"""Packaging guards: imports resolve, package hygiene holds, pyproject is wired."""

import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "src" / "prototyper"
BANNED = {"config", "models", "store", "model"}


def test_package_imports():
    import prototyper

    assert prototyper.__version__


def test_langgraph_surface_imports():
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt

    assert all([StateGraph, START, END, interrupt, Command, SqliteSaver])


def test_no_banned_top_level_names():
    names = {p.name for p in PKG.iterdir() if p.name != "__pycache__"}
    stems = {n.removesuffix(".py") for n in names}
    assert not (stems & BANNED), stems & BANNED


def test_src_has_no_init():
    assert not (REPO / "src" / "__init__.py").exists()


def test_pyproject_wiring():
    cfg = tomllib.loads((REPO / "pyproject.toml").read_text())
    pytest_cfg = cfg["tool"]["pytest"]["ini_options"]
    assert "src" in pytest_cfg["pythonpath"]
    assert "tests/prototyper" in pytest_cfg["testpaths"]
    assert any(m.startswith("slow:") for m in pytest_cfg["markers"])
    assert "prototyper" in cfg["tool"]["ruff"]["lint"]["isort"]["known-first-party"]
    assert "prototyper" in cfg["tool"]["uv"]["default-groups"]
