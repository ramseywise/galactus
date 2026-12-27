"""Item 6 of #77: the TS agent's model call has a deadline.

The behaviour test is vitest in a rendered project (`wiring.test.ts.jinja`);
these text assertions make the change fail here too, not only in the render.
"""

from pathlib import Path

AGENT_DIR = (
    Path(__file__).resolve().parents[3]
    / "template/_scaffold/{{ ts_project_root }}/{{ ts_source_root }}/agents/{{ ts_agent_dir }}"
)


def _read(rel: str) -> str:
    return (AGENT_DIR / rel).read_text()


def test_settings_define_a_validated_timeout() -> None:
    src = _read("settings.ts.jinja")
    assert "modelTimeoutMs" in src
    assert "TS_AGENT_MODEL_TIMEOUT_MS" in src
    assert "Number.isFinite" in src and "<= 0" in src  # fail closed on NaN / non-positive


def test_agent_passes_a_deadline_to_streamtext() -> None:
    src = _read("agent.ts.jinja")
    assert "settings.modelTimeoutMs" in src
    assert 'setTimeout(' in src and '"TimeoutError"' in src
    assert "abortSignal: deadline.signal" in src
    # the raw caller signal must no longer be passed straight through
    assert "abortSignal: options.abortSignal" not in src


def test_wiring_test_mock_has_the_timeout_and_covers_it() -> None:
    src = _read("__tests__/wiring.test.ts.jinja")
    assert "modelTimeoutMs: 120_000" in src
    assert "TimeoutError" in src
