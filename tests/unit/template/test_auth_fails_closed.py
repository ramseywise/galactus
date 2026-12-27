"""The scaffold's auth gates fail closed when their secret is unset.

Each gate is loaded straight from the template source with its project-local
imports stubbed, so no project render and no network is needed. `dotenv` is
stubbed too: a real `load_dotenv()` would read whatever `.env` sits above the
working directory.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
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
ROUTE_GUARD_SRC = SCAFFOLD_AI / "agents" / "route_guard.py"
ADK_PKG = "_scaffold_agents.demo.api"


def _load(name: str, path: Path) -> types.ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def _load_auth(
    monkeypatch, *, supabase_url: str, auth_disabled: bool, auth_local_dev: bool = False
) -> types.ModuleType:
    jwt_stub = types.ModuleType("jwt")
    jwt_stub.PyJWKClient = object
    for exc in ("PyJWTError", "InvalidKeyError", "PyJWKClientConnectionError", "PyJWKSetError"):
        setattr(jwt_stub, exc, type(exc, (Exception,), {}))

    def _decode(*a, **k):
        raise AssertionError("decode reached")

    jwt_stub.decode = _decode
    settings_stub = types.ModuleType("middleware.settings")
    settings_stub.settings = types.SimpleNamespace(
        supabase_url=supabase_url,
        auth_disabled=auth_disabled,
        auth_local_dev=auth_local_dev,
        supabase_jwt_secret="",
        supabase_jwt_jwks=False,
        supabase_anon_key="",
        supabase_service_key="",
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
    for key in [k for k in os.environ if k.startswith("SUPABASE_")]:
        monkeypatch.delenv(key)
    auth = _load_auth(monkeypatch, supabase_url="", auth_disabled=True, auth_local_dev=True)
    assert asyncio.run(auth.get_current_user_id(authorization="")) == auth.DEV_USER_ID


def test_jwt_gate_auth_disabled_alone_is_not_the_dev_fallback(monkeypatch):
    for key in [k for k in os.environ if k.startswith("SUPABASE_")]:
        monkeypatch.delenv(key)
    auth = _load_auth(monkeypatch, supabase_url="", auth_disabled=True)
    with pytest.raises(HTTPException) as err:
        asyncio.run(auth.get_current_user_id(authorization=""))
    assert err.value.status_code == 503


def _load_adk_main(
    monkeypatch, *, gateway_key: str, auth_disabled: str, cors: str | None = None
) -> types.ModuleType:
    monkeypatch.setenv("GATEWAY_API_KEY", gateway_key)
    monkeypatch.setenv("AUTH_DISABLED", auth_disabled)
    if cors is None:
        monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    else:
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", cors)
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
    # The route guard is plain FastAPI with no project imports: load the real one.
    monkeypatch.delitem(sys.modules, "_scaffold_agents.route_guard", raising=False)
    _load("_scaffold_agents.route_guard", ROUTE_GUARD_SRC)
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


# ---------------------------------------------------------------------------
# CORS: an allow-list from the environment, never a wildcard with credentials
# ---------------------------------------------------------------------------


def _preflight(main: types.ModuleType, origin: str):
    from fastapi.testclient import TestClient

    return TestClient(main.app).options(
        "/chat",
        headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
    )


def test_adk_cors_unset_allows_no_cross_origin(monkeypatch):
    """Missing config never widens access (app-boundaries.md section 5.2).

    Failed on main: allow_origins=["*"] with allow_credentials=True made Starlette
    reflect any Origin back, so any site could call /chat with the user's cookies.
    """
    main = _load_adk_main(monkeypatch, gateway_key="sekret", auth_disabled="", cors=None)
    response = _preflight(main, "https://evil.example")
    assert "access-control-allow-origin" not in response.headers


def test_adk_cors_allows_only_the_configured_origins(monkeypatch):
    main = _load_adk_main(
        monkeypatch,
        gateway_key="sekret",
        auth_disabled="",
        cors="https://app.example.com, https://admin.example.com",
    )
    allowed = _preflight(main, "https://admin.example.com")
    assert allowed.headers.get("access-control-allow-origin") == "https://admin.example.com"
    refused = _preflight(main, "https://evil.example")
    assert "access-control-allow-origin" not in refused.headers


def test_adk_cors_wildcard_with_credentials_refuses_to_start(monkeypatch):
    with pytest.raises(ValueError, match="CORS_ALLOWED_ORIGINS"):
        _load_adk_main(monkeypatch, gateway_key="sekret", auth_disabled="", cors="*")


def test_adk_chat_routes_are_guarded(monkeypatch):
    """/chat spends tokens: API key first, then a limit that fails closed."""
    main = _load_adk_main(monkeypatch, gateway_key="sekret", auth_disabled="")
    guard = sys.modules["_scaffold_agents.route_guard"]
    specs = {
        (method, route.path): guard.guard_spec(route)
        for route in main.app.routes
        if hasattr(route, "methods")
        for method in route.methods
    }
    assert specs[("POST", "/chat")].kind == "spend"
    assert specs[("POST", "/chat")].auth == "api_key"
    assert specs[("GET", "/chat/stream")].auth == "api_key"
