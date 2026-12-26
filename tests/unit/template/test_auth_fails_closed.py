"""The scaffold's auth gates fail closed when their secret is unset.

Each gate is loaded straight from the template source with its project-local
imports stubbed, so no project render and no network is needed. `dotenv` is
stubbed too: a real `load_dotenv()` would read whatever `.env` sits above the
working directory.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException

SCAFFOLD_AI = (
    Path(__file__).resolve().parents[3]
    / "template"
    / "_scaffold"
    / "{{ py_project_root }}"
    / "{{ ai_source_root }}"
)
AUTH_SRC = SCAFFOLD_AI / "middleware" / "auth.py.jinja"
ADK_MAIN_SRC = SCAFFOLD_AI / "agents" / "{{ adk_agent_dir }}" / "api" / "main.py"
ADK_PKG = "_scaffold_agents.demo.api"


def _load(name: str, path: Path) -> types.ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def _load_auth(monkeypatch, *, supabase_url: str, auth_disabled: bool) -> types.ModuleType:
    jwt_stub = types.ModuleType("jwt")
    jwt_stub.PyJWKClient = object
    settings_stub = types.ModuleType("middleware.settings")
    settings_stub.settings = types.SimpleNamespace(
        supabase_url=supabase_url, auth_disabled=auth_disabled
    )
    monkeypatch.setitem(sys.modules, "jwt", jwt_stub)
    monkeypatch.setitem(sys.modules, "middleware", types.ModuleType("middleware"))
    monkeypatch.setitem(sys.modules, "middleware.settings", settings_stub)
    monkeypatch.delitem(sys.modules, "_scaffold_auth", raising=False)
    return _load("_scaffold_auth", AUTH_SRC)


def test_jwt_gate_refuses_when_supabase_unset(monkeypatch):
    auth = _load_auth(monkeypatch, supabase_url="", auth_disabled=False)
    with pytest.raises(HTTPException) as err:
        asyncio.run(auth.get_current_user_id(authorization=""))
    assert err.value.status_code == 503


def test_jwt_gate_dev_fallback_needs_explicit_opt_out(monkeypatch):
    auth = _load_auth(monkeypatch, supabase_url="", auth_disabled=True)
    assert asyncio.run(auth.get_current_user_id(authorization="")) == auth.DEV_USER_ID


def _load_adk_main(monkeypatch, *, gateway_key: str, auth_disabled: str) -> types.ModuleType:
    monkeypatch.setenv("GATEWAY_API_KEY", gateway_key)
    monkeypatch.setenv("AUTH_DISABLED", auth_disabled)
    dotenv_stub = types.ModuleType("dotenv")
    dotenv_stub.load_dotenv = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "dotenv", dotenv_stub)
    # main.py names its app after the package's second part: agents.<name>.api.
    for name in ("_scaffold_agents", "_scaffold_agents.demo", ADK_PKG):
        pkg = types.ModuleType(name)
        pkg.__path__ = []
        monkeypatch.setitem(sys.modules, name, pkg)
    # main.py also imports the shared streaming module and the principal dependency; neither
    # is under test here, so each is a stub that supplies the names it imports.
    streaming_stub = types.ModuleType("_scaffold_agents.streaming")
    for attr in ("SENTINEL", "StreamGuardUnavailable", "TurnSink", "encode", "get_guard"):
        setattr(streaming_stub, attr, type(attr, (Exception,), {}))
    monkeypatch.setitem(sys.modules, "_scaffold_agents.streaming", streaming_stub)
    principal_stub = types.ModuleType(f"{ADK_PKG}.principal")
    principal_stub.current_principal = lambda: "p"
    principal_stub.startup_warnings = lambda: None
    monkeypatch.setitem(sys.modules, f"{ADK_PKG}.principal", principal_stub)
    session_stub = types.ModuleType(f"{ADK_PKG}.session_manager")
    session_stub._SENTINEL = object()
    session_stub.session_manager = object()
    session_stub.STREAM_IDLE_TIMEOUT_S = 30
    session_stub.SessionOwnershipError = type("SessionOwnershipError", (Exception,), {})
    monkeypatch.setitem(sys.modules, f"{ADK_PKG}.session_manager", session_stub)
    monkeypatch.delitem(sys.modules, f"{ADK_PKG}.main", raising=False)
    return _load(f"{ADK_PKG}.main", ADK_MAIN_SRC)


def test_adk_gateway_refuses_when_key_unset(monkeypatch):
    main = _load_adk_main(monkeypatch, gateway_key="", auth_disabled="")
    with pytest.raises(HTTPException) as err:
        main._require_api_key(key=None)
    assert err.value.status_code == 503


def test_adk_gateway_opt_out_and_key_check(monkeypatch):
    open_main = _load_adk_main(monkeypatch, gateway_key="", auth_disabled="1")
    assert open_main._require_api_key(key=None) is None

    keyed = _load_adk_main(monkeypatch, gateway_key="sekret", auth_disabled="1")
    assert keyed._require_api_key(key="sekret") is None
    with pytest.raises(HTTPException) as err:
        keyed._require_api_key(key="wrong")
    assert err.value.status_code == 401
