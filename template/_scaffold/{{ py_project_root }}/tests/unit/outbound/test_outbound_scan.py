"""Static guards on the outbound seam: signatures, import forms, tool reachability.

Static only: dynamic access (`importlib`, `getattr`, `__import__`, string-built names,
runtime registries, callables passed as data, third-party code that dials internally) is
not seen and not claimed. Python cannot stop in-process code that imports `httpx`; the
guard holds only while no model-reachable tool exposes raw HTTP or code execution.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import _outbound_scan as scan
import pytest

from core.outbound import fetch as fetch_mod
from core.outbound.fetch import safe_get

ROOT = Path(__file__).resolve().parents[3]


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


FETCH_STUB = {"core/outbound/fetch.py": "x = 1\n"}


def test_safe_get_requires_approval_kwarg():
    params = inspect.signature(safe_get).parameters
    for name in ("approval", "source_id"):
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["approval"].default is inspect.Parameter.empty


def test_safe_get_public_signature_has_no_transport():
    params = inspect.signature(safe_get).parameters
    assert "transport" not in params
    assert all(p.kind is not inspect.Parameter.VAR_KEYWORD for p in params.values())
    assert "requester_id" not in params
    files = scan.scan_set(ROOT)
    assert scan.seam_violations(ROOT, files) == []
    assert fetch_mod._network_backend_factory is not None


def test_pinned_transport_not_imported_outside_outbound():
    files = scan.scan_set(ROOT)
    assert scan.import_violations(ROOT, files) == []
    import core.outbound as pkg

    assert "_PinnedTransport" not in pkg.__all__
    assert not hasattr(pkg, "PinnedTransport") and not hasattr(pkg, "_PinnedTransport")


RED_FORMS = {
    "relative_up": {"core/sources/x.py": "from ..outbound.transport import _PinnedTransport\n"},
    "sibling_not_fetch": {"core/outbound/other.py": "from .transport import _PinnedTransport\n"},
    "module_then_attr": {
        "core/sources/x.py": "from core.outbound import transport\nt = transport._PinnedTransport(1)\n"
    },
    "import_as": {"core/sources/x.py": "import core.outbound.transport as t\nt._PinnedTransport\n"},
    "from_as": {"core/sources/x.py": "from core.outbound.transport import _PinnedTransport as P\n"},
    "package_then_module": {
        "core/sources/x.py": "from core import outbound\noutbound.transport._PinnedTransport\n"
    },
}


@pytest.mark.parametrize("form", sorted(RED_FORMS))
def test_pinned_transport_import_forms_red(tmp_path, form):
    root = _tree(tmp_path, {**FETCH_STUB, **RED_FORMS[form]})
    assert scan.import_violations(root, scan.scan_set(root)), form


def test_pinned_transport_import_forms_green_controls(tmp_path):
    root = _tree(
        tmp_path,
        {
            **FETCH_STUB,
            "core/sources/a.py": "from core.outbound import safe_get\n",
            "core/sources/b.py": "from ..outbound import safe_get\n",
        },
    )
    assert scan.import_violations(root, scan.scan_set(root)) == []


def test_outbound_scan_not_vacuous(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(AssertionError):
        scan.scan_set(tmp_path / "empty")
    broken = _tree(tmp_path / "broken", {**FETCH_STUB, "core/x.py": "def (:\n"})
    with pytest.raises(SyntaxError):
        scan.import_violations(broken, scan.scan_set(broken))
    leaky = _tree(
        tmp_path / "leaky",
        {
            **FETCH_STUB,
            "tests/helpers.py": "from core.outbound.transport import _PinnedTransport\n",
        },
    )
    assert scan.import_violations(leaky, scan.scan_set(leaky))
    exempt = _tree(
        tmp_path / "exempt",
        {
            **FETCH_STUB,
            "tests/unit/outbound/t.py": "from core.outbound.transport import _PinnedTransport\n",
        },
    )
    assert scan.import_violations(exempt, scan.scan_set(exempt)) == []
    assert scan.scan_set(ROOT)


def test_seam_assignment_is_flagged(tmp_path):
    root = _tree(
        tmp_path,
        {
            **FETCH_STUB,
            "core/sources/x.py": "import core.outbound.fetch as f\nf._network_backend_factory = None\n",
        },
    )
    assert scan.seam_violations(root, scan.scan_set(root))


def test_redirect_join_uses_httpx_only():
    src = Path(inspect.getsourcefile(fetch_mod)).read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("urllib")
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("urllib") for a in node.names)
        if isinstance(node, ast.Call):
            fn = node.func
            assert getattr(fn, "attr", getattr(fn, "id", "")) not in {
                "urljoin",
                "urlparse",
                "urlsplit",
            }
    assert ".join(" in src


# ---- tool reachability -----------------------------------------------------------------


def _tool_tree(tmp_path, entry: str, helper: str | None = None, extra: dict | None = None):
    files = {
        **FETCH_STUB,
        "agents/tools.py": entry,
        **({"agents/helper.py": helper} if helper else {}),
        **(extra or {}),
    }
    return _tree(tmp_path, files)


def test_reachability_red_two_hops_through_a_helper(tmp_path):
    root = _tool_tree(
        tmp_path,
        "from agents.helper import fetch_it\ndef run_tool(query):\n    return fetch_it(query)\n",
        "import httpx\ndef fetch_it(q):\n    return httpx.get(f'https://x/{q}')\n",
    )
    n, found = scan.tool_findings(root)
    assert n == 1 and found


def test_reachability_red_wraps_research(tmp_path):
    root = _tool_tree(
        tmp_path,
        "from integrations.web_research import research\ndef run_tool(query):\n    return research(query)\n",
        extra={"integrations/web_research.py": "def research(query):\n    return query\n"},
    )
    n, found = scan.tool_findings(root)
    assert n == 1 and any("web_research.research" in f for f in found)


def test_reachability_red_code_exec_through_a_helper(tmp_path):
    root = _tool_tree(
        tmp_path,
        "from agents.helper import go\ndef run_tool(cmd):\n    return go(cmd)\n",
        "import subprocess\ndef go(c):\n    return subprocess.run(c)\n",
    )
    assert scan.tool_findings(root)[1]


def test_reachability_green_control(tmp_path):
    root = _tool_tree(
        tmp_path, "def run_tool(key):\n    store = {'a': 1}\n    return store.get(key)\n"
    )
    assert scan.tool_findings(root) == (1, [])


def test_reachability_schema_names(tmp_path):
    root = _tool_tree(tmp_path, "def run_tool(source_id, approval):\n    return 1\n")
    assert scan.tool_findings(root)[1]


def test_agent_tools_expose_no_raw_http_or_code_exec():
    """Static reachability over this tree's own code; see the module docstring for scope."""
    n, found = scan.tool_findings(ROOT)
    if n == 0:
        # A render with no tool registry has nothing to reach from; prove that, not assume it.
        assert not scan.has_registry_marker(ROOT), (
            "registry markers present but no entry point found"
        )
    assert found == []
