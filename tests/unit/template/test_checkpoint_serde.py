"""Checkpoint deserialisation is strict: only listed types load, nothing stored is run.

The helper is loaded straight from the template source (it is plain Python, no Jinja), so
no render and no database is needed. The crafted bytes are built by hand with ormsgpack,
not by the serialiser under test, so the test does not trust the code it checks.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
import types
from pathlib import Path

import ormsgpack
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.serde import jsonplus
from pydantic import BaseModel

HELPER_SRC = (
    Path(__file__).resolve().parents[3]
    / "template"
    / "_scaffold"
    / "{{ py_project_root }}"
    / "{{ ai_source_root }}"
    / "agents"
    / "checkpoint_serde.py"
)


def _load() -> types.ModuleType:
    name = "_scaffold_checkpoint_serde"
    loader = importlib.machinery.SourceFileLoader(name, str(HELPER_SRC))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


serde_mod = _load()


class Source(BaseModel):
    id: str
    title: str
    score: float


def _crafted(module: str, name: str, args: tuple) -> bytes:
    """A msgpack constructor ext naming module.name(*args), as an attacker would store it."""
    payload = ormsgpack.packb((module, name, args), option=ormsgpack.OPT_NON_STR_KEYS)
    return ormsgpack.packb(ormsgpack.Ext(jsonplus.EXT_CONSTRUCTOR_POS_ARGS, payload))


def test_registered_state_type_and_messages_round_trip_with_types_intact() -> None:
    serde = serde_mod.strict_serde(Source)
    value = {
        "sources": [Source(id="a", title="t", score=0.5)],
        "messages": [HumanMessage("q"), AIMessage("a")],
        "n": 3,
    }
    out = serde.loads_typed(serde.dumps_typed(value))
    assert out["sources"] == value["sources"]
    assert isinstance(out["sources"][0], Source)
    assert [type(m) for m in out["messages"]] == [HumanMessage, AIMessage]


def test_unregistered_type_does_not_round_trip_as_its_class() -> None:
    """The allowlist is load-bearing: a type left off comes back as plain data."""
    serde = serde_mod.strict_serde()
    out = serde.loads_typed(serde.dumps_typed([Source(id="a", title="t", score=0.5)]))
    assert out == [{"id": "a", "title": "t", "score": 0.5}]


def test_crafted_unlisted_constructor_not_executed(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    data = _crafted("os", "system", (f"touch {marker}",))
    out = serde_mod.strict_serde(Source).loads_typed(("msgpack", data))
    # Observed on langgraph-checkpoint 4.4.2 (jsonplus.py ext_hook): a blocked constructor
    # returns its raw argument, it does not raise and does not call.
    assert out == [f"touch {marker}"]
    assert not marker.exists()


def test_never_the_permissive_default() -> None:
    for serde in (serde_mod.strict_serde(), serde_mod.strict_serde(Source)):
        assert serde._allowed_msgpack_modules is not True
        assert (
            serde._allowed_msgpack_modules is None
            or (
                "os",
                "system",
            )
            not in serde._allowed_msgpack_modules
        )


class _FakeSaver:
    serde = jsonplus.JsonPlusSerializer()


def test_harden_takes_effect_on_a_fake_saver() -> None:
    saver = _FakeSaver()
    assert saver.serde._allowed_msgpack_modules is True  # permissive until hardened
    returned = serde_mod.harden(saver, Source)
    assert returned is saver
    assert saver.serde._allowed_msgpack_modules is not True
    assert (Source.__module__, "Source") in saver.serde._allowed_msgpack_modules


def test_harden_takes_effect_on_a_real_postgres_saver() -> None:
    postgres = pytest.importorskip("langgraph.checkpoint.postgres")
    saver = postgres.PostgresSaver(conn=object())  # no connection is opened or used
    assert saver.serde._allowed_msgpack_modules is True
    serde_mod.harden(saver, Source)
    assert saver.serde._allowed_msgpack_modules is not True
    data = saver.serde.dumps_typed({"s": Source(id="a", title="t", score=1.0)})
    assert isinstance(saver.serde.loads_typed(data)["s"], Source)


def test_dependency_floors_carry_the_strict_serde_kwarg() -> None:
    """allowed_msgpack_modules first shipped in langgraph-checkpoint 4.0.1; postgres 3.1.0
    is the first release that requires >=4.1. A lower floor resolves, then fails at import."""
    text = (HELPER_SRC.parents[3] / "pyproject.toml.jinja").read_text()
    assert '"langgraph-checkpoint>=4.0.1"' in text
    assert '"langgraph-checkpoint-postgres>=3.1.0"' in text
