"""Shape test for .claude/specs/ai-reliability-contract.md (galactus#81).

Holds the page to one section per policy, four labels each, resolvable
pointers and the implementing issues. It cannot judge whether a conformance
check is good; the implementing PR does that with its own red run.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPECS = ROOT / ".claude" / "specs"
PAGE = SPECS / "ai-reliability-contract.md"

SECTIONS = [
    "Error categories",
    "One deadline",
    "Tool errors",
    "Spend reservations",
    "Cancellation",
    "Eval failures",
    "Human approval",
]
LABELS = ["**Rule.**", "**Detail.**", "**Conformance check.**", "**Implemented by.**"]
REQUIRED_GALACTUS_ISSUES = {72, 77, 78, 79, 80}


def _sections() -> list[tuple[int, str, str]]:
    text = PAGE.read_text()
    parts = re.split(r"^## (\d+)\. (.+)$", text, flags=re.M)
    # parts: [preamble, num, title, body, num, title, body, ...]
    out = []
    for i in range(1, len(parts), 3):
        body = re.split(r"^---$|^## ", parts[i + 2], flags=re.M)[0]
        out.append((int(parts[i]), parts[i + 1], body))
    return out


def _label_text(body: str, label: str) -> str:
    m = re.search(
        re.escape(label) + r"(.*?)(?=^\*\*[A-Z][a-z ]+\.\*\*|\Z)", body, flags=re.S | re.M
    )
    assert m, f"label {label} missing"
    return m.group(1)


def test_policy_titles_in_order():
    titles = [t for _, t, _ in _sections()]
    assert len(titles) >= len(SECTIONS)
    for expected, actual in zip(SECTIONS, titles[: len(SECTIONS)], strict=True):
        assert actual.startswith(expected), (expected, actual)
    assert [n for n, _, _ in _sections()] == list(range(1, len(titles) + 1))


def test_every_policy_has_four_labels():
    for num, title, body in _sections():
        for label in LABELS:
            assert label in body, f"section {num} ({title}) lacks {label}"


def _resolves(spec: str, ref: str | None) -> bool:
    path = SPECS / spec
    if not path.exists():
        return False
    if ref is None:
        return True
    text = path.read_text()
    major, _, minor = ref.partition(".")
    if not re.search(rf"^##+ {re.escape(major)}[. ]", text, flags=re.M):
        return False
    if not minor:
        return True
    # numbered list item under that section
    sec = re.split(rf"^##+ {re.escape(major)}[. ].*$", text, flags=re.M)[1]
    sec = re.split(r"^## ", sec, flags=re.M)[0]
    return re.search(rf"^{re.escape(minor)}\. ", sec, flags=re.M) is not None


def test_detail_pointers_resolve():
    checked = 0
    for num, _, body in _sections():
        current = None
        for tok in re.findall(r"`([^`]+)`", _label_text(body, "**Detail.**")):
            m = re.match(r"^([a-z0-9-]+\.md)(?: §(\S+))?$", tok)
            if m:
                current, ref = m.group(1), m.group(2)
            else:
                m = re.match(r"^§(\S+)$", tok)
                if not m:
                    continue  # code path or other literal
                assert current, f"section {num}: bare {tok} with no file before it"
                ref = m.group(1)
            assert _resolves(current, ref), f"section {num}: {current} §{ref} does not resolve"
            checked += 1
    assert checked >= len(SECTIONS)


def test_implementing_issues_named():
    named = set()
    for _, _, body in _sections():
        for m in re.finditer(
            r"galactus#(\d+)|(?<![a-z])#(\d+)", _label_text(body, "**Implemented by.**")
        ):
            named.add(int(m.group(1) or m.group(2)))
    # kiez#/librarian# numbers also match the bare form; only require inclusion
    assert named >= REQUIRED_GALACTUS_ISSUES, REQUIRED_GALACTUS_ISSUES - named


def test_readme_lists_page():
    assert "ai-reliability-contract.md" in (SPECS / "README.md").read_text()


def test_eval_check_covers_report_fields():
    body = next(b for n, _, b in _sections() if n == 6)
    check = _label_text(body, "**Conformance check.**").lower()
    for word in ["trial", "held-out", "calibration", "uncertainty"]:
        assert word in check, f"policy 6 check does not mention {word!r}"


def test_tool_errors_check_names_scaffold_test():
    body = next(b for n, _, b in _sections() if n == 3)
    check = _label_text(body, "**Conformance check.**")
    name = "test_backend_failure_is_an_error_result"
    assert name in check
    assert "TypeScript" in check
    # the named test must exist, so a rename turns this red
    tests = list((ROOT / "template" / "mcp").glob("*/tests/test_server.py.jinja"))
    assert any(f"def {name}(" in t.read_text() for t in tests), f"{name} not found in {tests}"
