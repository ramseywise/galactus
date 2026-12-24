"""The architecture page and the README against the code they describe.

`docs/architecture.spec.json` is hand-written, and so are the README tables. Both state
paths, names and counts that the code can contradict the day after they are written.
These tests read the docs and the repository and fail, naming the doc line, when:

- a cited path is not in the repository;
- a file a table gives as the home of a part holds no code;
- a count or a name list (prototyper nodes, exit codes, review subcommands, hooks,
  agents, workflows, the reference run's test count) no longer matches the code.

No model is involved and nothing is rendered. What is not checked here: sentences whose
truth needs judgement (the `design-claims` agent reads those on request), numbers the
page dates ("collected on 2026-12-10"), and counts of rows inside the page itself (the
renderer's own lint does that).
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO / "docs" / "architecture.spec.json"
SPEC_TEXT = SPEC_PATH.read_text(encoding="utf-8")
SPEC = json.loads(SPEC_TEXT)
README = REPO / "README.md"
CLAUDE_MD = REPO / "CLAUDE.md"

sys.path.insert(0, str(REPO))  # `review` and `src` are import roots under pytest already

NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15,
}  # fmt: skip


# --- the repository as a clone sees it -----------------------------------------------------


def _tracked() -> tuple[frozenset[str], frozenset[str]]:
    """Tracked files and their directories. A git-ignored file exists on one machine
    only, so the disk is not the authority; outside a git checkout it has to be."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True, check=True
        ).stdout
        files = frozenset(p for p in out.split("\0") if p)
    except (OSError, subprocess.CalledProcessError):
        files = frozenset(
            str(p.relative_to(REPO))
            for p in REPO.rglob("*")
            if p.is_file() and ".git" not in p.parts
        )
    dirs = {"/".join(f.split("/")[:i]) for f in files for i in range(1, f.count("/") + 1)}
    return files, frozenset(dirs)


FILES, DIRS = _tracked()


def exists(path: str) -> bool:
    path = path.rstrip("/")
    return path in FILES or path in DIRS


def exists_somewhere(name: str) -> bool:
    """A bare name (`verdict.py`, `specs/README.md`) is in the repository if some tracked
    path ends with it."""
    name = name.rstrip("/")
    tail = "/" + name
    return (
        exists(name) or any(p.endswith(tail) for p in FILES) or any(d.endswith(tail) for d in DIRS)
    )


# Paths the docs cite that a clone does not hold, each with the reason. A path leaves this
# table when it is tracked or when the doc stops citing it; an entry the docs no longer
# cite fails `test_the_not_in_a_clone_table_has_no_dead_entries`.
LOCAL_RUN = (
    "a run the README lists that is kept on one machine and not tracked (decision of 2026-12-23)"
)
NOT_IN_A_CLONE = {
    ".claude/notes/handover.md": "git-ignored by design: the live handover file",
    "notes/": "git-ignored by design: `.claude/notes/`",
    "designs/": "git-ignored: private decks",
    "worktrees/": "git-ignored: git worktrees",
    "ontosmith/": "git-ignored: a vendored study",
    "galactus/": "the repository's own directory name, not a path inside it",
    ".claude/docs/plans/2026-12-10-design-to-scaffold-build.md": "plan docs are git-ignored",
    "decisions/": "`.claude/docs/decisions/` is git-ignored working output",
    "reviews/": "`.claude/docs/reviews/` is git-ignored working output",
    "research/": "`.claude/docs/research/` is git-ignored working output",
    "trace.jsonl": "a file the prototyper writes in a run directory, not a repository path",
    "runs/ai/order-voice": LOCAL_RUN,
    "runs/ml/best-time-to-call-challenge": LOCAL_RUN,
    # Untracked 2026-12-24: not on .gitignore's publish list (tests/unit/template/test_runs_tracking.py).
    "runs/ml/customer segmentation": LOCAL_RUN,
}
LOCAL_RUNS = sorted(p for p, why in NOT_IN_A_CLONE.items() if why == LOCAL_RUN)

PATH_SUFFIXES = (
    ".py",
    ".sh",
    ".md",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".html",
    ".sqlite",
)
NOT_A_PATH = re.compile(r"[<>*$~{}=\s]")


def cited_paths(text: str) -> list[str]:
    """Backticked tokens that read as a path in this repository.

    Left out: slash commands, placeholders (`<run_dir>/...`), globs, shell commands and
    anything with a space; none of those names one file.
    """
    found = []
    for token in re.findall(r"`([^`\n]+)`", text):
        if NOT_A_PATH.search(token) or token.startswith(("/", "-", "@", "..")):
            continue
        if "/" in token or token.endswith(PATH_SUFFIXES):
            found.append(token)
    return sorted(set(found))


def line_of(doc: Path, needle: str) -> str:
    for number, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
        if needle in line:
            return f"{doc.relative_to(REPO)}:{number}"
    return f"{doc.relative_to(REPO)}:?"


def plate(plate_id: str) -> dict:
    for tab in SPEC["tabs"]:
        for p in tab["plates"]:
            if p["id"] == plate_id:
                return p
    raise AssertionError(f"docs/architecture.spec.json has no plate {plate_id!r}")


def table(plate_id: str, first_head: str) -> dict:
    for t in plate(plate_id).get("tables", []):
        if t["head"][0] == first_head:
            return t
    raise AssertionError(f"plate {plate_id!r} has no table whose first column is {first_head!r}")


def said(text: str, noun: str, where: str) -> int:
    """The number a sentence gives before `noun`: 'Nine nodes' -> 9, '7 subcommands' -> 7."""
    m = re.search(rf"\b([A-Za-z]+|\d+)\s+{noun}", text)
    assert m, f"{where}: the text no longer says how many {noun!r}: {text!r}"
    word = m.group(1).lower()
    assert word.isdigit() or word in NUMBER_WORDS, f"{where}: {m.group(0)!r} is not a count"
    return int(word) if word.isdigit() else NUMBER_WORDS[word]


def holds_code(path: str) -> bool:
    """A Python file with a statement beyond its docstring and imports, or a shell file
    with a line that is not a comment."""
    text = (REPO / path).read_text(encoding="utf-8")
    if path.endswith(".py"):
        body = ast.parse(text).body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            body = body[1:]
        return any(not isinstance(node, (ast.Import, ast.ImportFrom)) for node in body)
    return any(ln.strip() and not ln.lstrip().startswith("#") for ln in text.splitlines())


# --- paths -------------------------------------------------------------------------------


@pytest.mark.parametrize("doc", [SPEC_PATH, README], ids=["architecture", "readme"])
def test_every_cited_path_is_in_the_repository(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    missing = [
        f"{line_of(doc, f'`{p}`')} cites `{p}`"
        for p in cited_paths(text)
        if p not in NOT_IN_A_CLONE and not exists_somewhere(p)
    ]
    assert not missing, "cited, and not a tracked path in this repository:\n  " + "\n  ".join(
        missing
    )


def test_the_not_in_a_clone_table_has_no_dead_entries() -> None:
    readme = README.read_text(encoding="utf-8")
    cited = set(cited_paths(SPEC_TEXT)) | set(cited_paths(readme)) | set(_link_targets(readme))
    # `cited_paths` skips tokens with a space; a run directory with one is still cited
    # when a doc quotes it verbatim in backticks.
    cited |= {p for p in NOT_IN_A_CLONE if f"`{p}`" in readme or f"`{p}`" in SPEC_TEXT}
    dead = sorted(set(NOT_IN_A_CLONE) - cited)
    assert not dead, f"NOT_IN_A_CLONE lists paths no doc cites any more: {dead}"
    now_tracked = sorted(p for p in NOT_IN_A_CLONE if p != "galactus/" and exists(p))
    assert not now_tracked, f"NOT_IN_A_CLONE lists paths that are tracked now: {now_tracked}"


# The plates whose tables give one file per part. Their File or Path column is resolved
# against this directory and nowhere else, so deleting or renaming the file fails here
# even when another directory has a file of the same name.
PART_TABLES = {
    "prototyper": ("Part", "src/prototyper"),
    "reviewc": ("Part", ""),
    "canon": ("Part", ""),
    "hooks": ("Hook", ".claude/hooks"),
}


def _part_files() -> list[tuple[str, str, str]]:
    out = []
    for plate_id, (first_head, base) in PART_TABLES.items():
        t = table(plate_id, first_head)
        column = 0 if first_head == "Hook" else 1
        for row in t["rows"]:
            for token in re.findall(r"`([^`]+)`", row[column]):
                path = f"{base}/{token}".lstrip("/")
                if "/" in token.rstrip("/") and not exists(path) and exists(token):
                    path = token  # given from the repository root
                out.append((plate_id, token, path))
    return out


@pytest.mark.parametrize(("plate_id", "token", "path"), _part_files(), ids=lambda v: str(v))
def test_a_part_points_at_code_that_exists(plate_id: str, token: str, path: str) -> None:
    where = f"{line_of(SPEC_PATH, f'`{token}`')} (plate {plate_id})"
    assert exists(path), (
        f"{where} gives `{token}` as the home of a part; {path} is not in the repository"
    )
    if path.endswith((".py", ".sh")):
        assert holds_code(path), (
            f"{where} gives `{token}` as the home of a part; {path} holds no code"
        )
    elif path.rstrip("/") in DIRS:
        inside = [f for f in FILES if f.startswith(path.rstrip("/") + "/")]
        assert inside, f"{where}: {path} holds no tracked file"


# --- the prototyper ------------------------------------------------------------------------


def test_the_prototyper_figure_draws_the_graphs_nodes() -> None:
    from prototyper.graph import NODES

    figure = plate("prototyper")["figure"]["nodes"]
    drawn = {n["title"] for n in figure if n.get("kind") != "store"}
    where = line_of(SPEC_PATH, '"id": "prototyper"')
    assert drawn == set(NODES), (
        f"{where}: the figure and `prototyper.graph.NODES` differ: "
        f"drawn only {sorted(drawn - set(NODES))}, in the code only {sorted(set(NODES) - drawn)}"
    )


def test_the_prototyper_table_counts_nodes_and_conditional_edges() -> None:
    from prototyper.graph import NODES

    row = table("prototyper", "Part")["rows"][0][2]
    where = line_of(SPEC_PATH, row)
    assert said(row, "nodes", where) == len(NODES), f"{where}: the graph has {len(NODES)} nodes"
    source = (REPO / "src/prototyper/graph.py").read_text(encoding="utf-8")
    conditional = len(re.findall(r"\.add_conditional_edges\(", source))
    assert said(row, "conditional edges", where) == conditional, (
        f"{where}: graph.py adds {conditional} conditional edges"
    )


def test_the_exit_codes_on_the_page_are_the_cli_exit_codes() -> None:
    from prototyper import cli

    caption = plate("prototyper")["caption"]
    where = line_of(SPEC_PATH, "Exit codes:")
    listed = caption.split("Exit codes:")[1]
    stated = {words.strip(): int(code) for code, words in re.findall(r"(\d+) ([a-z ]+)", listed)}
    in_code = {
        "complete": cli.EXIT_COMPLETE,
        "error": cli.EXIT_ERROR,
        "the live guard refused": cli.EXIT_LIVE_GUARD,
        "render failed": cli.EXIT_RENDER_FAILED,
        "abandoned": cli.EXIT_ABANDONED,
        "paused at a gate": cli.EXIT_PAUSED,
    }
    assert stated == in_code, f"{where}: the page says {stated}, prototyper/cli.py says {in_code}"
    constants = {v for k, v in vars(cli).items() if k.startswith("EXIT_") and isinstance(v, int)}
    assert constants == set(in_code.values()), (
        f"prototyper/cli.py has exit codes this test does not know: {constants - set(in_code.values())}"
    )


# --- the review engine ---------------------------------------------------------------------


def _review_subcommands() -> list[str]:
    import argparse

    from review.cli import build_parser

    actions = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return sorted(actions[0].choices)


def test_the_review_subcommand_count_is_the_parsers() -> None:
    have = _review_subcommands()
    for text in (
        " ".join(
            next(n for n in plate("containers")["figure"]["nodes"] if n["id"] == "review")["lines"]
        ),
        next(r for r in table("reviewc", "Part")["rows"] if r[0] == "CLI")[2],
    ):
        where = line_of(SPEC_PATH, text.split(";")[0].split(" pure")[0][-14:])
        assert said(text, "subcommands", where) == len(have), (
            f"{where}: review.cli has {len(have)}: {have}"
        )


def test_review_subcommands_named_on_the_page_exist() -> None:
    have = set(_review_subcommands())
    named = set(re.findall(r"`review(?:\.cli)? ([a-z-]+)`", SPEC_TEXT))
    assert named, "the page no longer names a review subcommand; this test checks nothing"
    assert named <= have, (
        f"{line_of(SPEC_PATH, sorted(named - have)[0])}: no such review subcommand: {sorted(named - have)}"
    )


def test_the_rung_count_is_the_verdict_ladders() -> None:
    source = (REPO / "review/verdict.py").read_text(encoding="utf-8")
    rungs = {int(n) for n in re.findall(r"# Rungs? (\d)", source)} | {
        int(n) for n in re.findall(r"# Rungs \d-(\d)", source)
    }
    ladder = max(rungs) + 1
    for text in re.findall(r"[^\"]*\bfive rungs[^\"]*", SPEC_TEXT, flags=re.IGNORECASE):
        where = line_of(SPEC_PATH, text)
        assert said(text, "rungs", where) == ladder, (
            f"{where}: review/verdict.py has {ladder} rungs"
        )
    assert re.search(r"rungs", SPEC_TEXT), "the page no longer counts the rungs"


def test_the_dimension_file_count_is_the_directorys() -> None:
    caption = plate("reviewc")["caption"]
    where = line_of(SPEC_PATH, "Dimension files live in")
    prefix = ".claude/skills/review-shared/dimensions/"
    have = [f for f in FILES if f.startswith(prefix) and f.endswith(".md")]
    assert said(caption, "files on the date", where) == len(have), (
        f"{where}: {prefix} holds {len(have)} files"
    )


# --- hooks, agents, workflows --------------------------------------------------------------


def _hooks() -> tuple[set[str], set[str], set[str]]:
    """(hook scripts, the ones settings.json registers, the ones with a test file)."""
    scripts = {
        Path(f).name
        for f in FILES
        if re.fullmatch(r"\.claude/hooks/[a-z_]+\.sh", f) and Path(f).name != "lib.sh"
    }
    settings = (REPO / ".claude/settings.json").read_text(encoding="utf-8")
    registered = {name for name in scripts if f"hooks/{name}" in settings}
    tested = {name for name in scripts if f".claude/hooks/tests/test_{name}" in FILES}
    return scripts, registered, tested


def test_the_hook_table_lists_every_hook_and_its_registration() -> None:
    scripts, registered, _ = _hooks()
    rows = table("hooks", "Hook")["rows"]
    listed = {re.search(r"`([^`]+)`", r[0]).group(1): r[3] for r in rows}
    where = line_of(SPEC_PATH, '"id": "hooks"')
    assert set(listed) == scripts, (
        f"{where}: the hook table and .claude/hooks/ differ: listed only "
        f"{sorted(set(listed) - scripts)}, on disk only {sorted(scripts - set(listed))}"
    )
    wrong = {
        name: said_registered
        for name, said_registered in listed.items()
        if (said_registered == "Yes") != (name in registered)
    }
    assert not wrong, (
        f"{where}: 'Registered in the repo' disagrees with .claude/settings.json for {wrong}"
    )


def test_the_hook_claim_counts_what_the_tree_holds() -> None:
    scripts, registered, tested = _hooks()
    claim = plate("hooks")["claim"]
    where = line_of(SPEC_PATH, claim)
    assert said(claim, "hooks are registered", where) == len(registered), (
        f"{where}: settings.json registers {len(registered)}"
    )
    assert said(claim, "guards are not", where) == len(scripts - registered), (
        f"{where}: {sorted(scripts - registered)} are not registered"
    )
    m = re.search(r"([A-Za-z]+) of the ([a-z]+) have tests", claim)
    assert m, f"{where}: the claim no longer says how many hooks have tests"
    assert (NUMBER_WORDS[m.group(1).lower()], NUMBER_WORDS[m.group(2)]) == (
        len(tested),
        len(scripts),
    ), f"{where}: {len(tested)} of {len(scripts)} hooks have a test under .claude/hooks/tests/"


def _agents() -> dict[str, str]:
    out = {}
    for f in FILES:
        if re.fullmatch(r"\.claude/agents/[a-z-]+\.md", f):
            text = (REPO / f).read_text(encoding="utf-8")
            out[Path(f).stem] = re.search(r"^model:\s*(\S+)", text, flags=re.MULTILINE).group(1)
    return out


def test_the_agent_count_is_the_agents_directorys() -> None:
    built = next(row[1] for row in SPEC["meta"] if row[0] == "Built")
    where = line_of(SPEC_PATH, built)
    agents = _agents()
    assert said(built, "agents", where) == len(agents), (
        f"{where}: .claude/agents/ holds {sorted(agents)}"
    )


def test_each_agents_model_on_the_trust_table_is_its_frontmatter() -> None:
    agents = _agents()
    checked = 0
    for row in table("trust", "Principal")["rows"]:
        m = re.fullmatch(r"(.+) \((sonnet|haiku|opus)\)", row[0])
        if not m:
            continue
        for name in re.findall(r"`([a-z-]+)`", m.group(1)):
            checked += 1
            where = line_of(SPEC_PATH, row[0])
            assert name in agents, f"{where}: there is no agent {name!r} in .claude/agents/"
            assert agents[name] == m.group(2), (
                f"{where}: {name} runs on {agents[name]}, the page says {m.group(2)}"
            )
    assert checked >= 4, "the trust table no longer names agents with their model"


def test_every_agent_is_a_principal_on_the_trust_table() -> None:
    principals = " ".join(row[0] for row in table("trust", "Principal")["rows"])
    absent = sorted(name for name in _agents() if f"`{name}`" not in principals)
    where = line_of(SPEC_PATH, '"id": "trust"')
    assert not absent, (
        f"{where}: agents in .claude/agents/ with no row in the trust table: {absent}"
    )


def test_the_workflow_count_is_the_workflows_directorys() -> None:
    lines = " ".join(
        next(n for n in plate("context")["figure"]["nodes"] if n["id"] == "gh")["lines"]
    )
    where = line_of(SPEC_PATH, "Actions:")
    have = [f for f in FILES if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", f)]
    assert said(lines, "workflows", where) == len(have), (
        f"{where}: .github/workflows/ holds {len(have)}"
    )


# --- runs ----------------------------------------------------------------------------------


def _runs() -> list[str]:
    return sorted(
        {"/".join(f.split("/")[:3]) for f in FILES if re.match(r"runs/(ai|ml)/[^/]+/", f)}
    )


def test_the_run_counts_are_the_runs_directories() -> None:
    """Some runs are kept on one machine, so a clone cannot count their files. The total
    is exact (tracked runs plus the declared local ones); the design-doc and page counts
    are held between what the tracked runs show and that plus the local runs."""
    tracked = _runs()
    total = len(tracked) + len(LOCAL_RUNS)
    built = next(row[1] for row in SPEC["meta"] if row[0] == "Built")
    assert said(built, "runs", line_of(SPEC_PATH, built)) == total, (
        f"tracked runs {tracked} plus local runs {LOCAL_RUNS}"
    )

    evidence = next(r for r in table("coverage", "Promise")["rows"] if r[0].startswith("R1"))[2]
    where = line_of(SPEC_PATH, evidence)
    m = re.search(
        r"([A-Za-z]+) of ([a-z]+) runs have `docs/DESIGN.md`; ([a-z]+) have a rendered page",
        evidence,
    )
    assert m, f"{where}: the evidence no longer counts runs with a design doc"
    designed_said, total_said, paged_said = (NUMBER_WORDS[w.lower()] for w in m.groups())
    assert total_said == total, f"{where}: there are {total} runs"
    designed = len([r for r in tracked if f"{r}/docs/DESIGN.md" in FILES])
    paged = len([r for r in tracked if f"{r}/docs/architecture.html" in FILES])
    extra = len(LOCAL_RUNS)
    assert designed <= designed_said <= designed + extra, (
        f"{where}: {designed} tracked runs have docs/DESIGN.md, and {extra} runs are local"
    )
    assert paged <= paged_said <= paged + extra, (
        f"{where}: {paged} tracked runs have docs/architecture.html, and {extra} runs are local"
    )


def test_every_run_on_disk_is_in_the_readme_table() -> None:
    text = README.read_text(encoding="utf-8")
    unlisted = [r for r in _runs() if f"`{r}`" not in text]
    assert not unlisted, (
        f"{line_of(README, '## Runs')}: tracked runs with no row in the runs table: {unlisted}"
    )


def test_the_reference_runs_test_count_in_claude_md_is_what_pytest_collects() -> None:
    text = CLAUDE_MD.read_text(encoding="utf-8")
    m = re.search(r"keep its (\d+) tests green", text)
    assert m, "CLAUDE.md no longer states the reference run's test count"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "runs/ai/marketing-comms/tests", "--collect-only", "-q",
         "-p", "no:cacheprovider"],
        cwd=REPO, capture_output=True, text=True, check=False,
    )  # fmt: skip
    collected = re.search(r"(\d+)(?:/\d+)? tests? collected", done.stdout)
    assert collected, (
        f"pytest collected nothing readable:\n{done.stdout[-400:]}{done.stderr[-400:]}"
    )
    assert int(m.group(1)) == int(collected.group(1)), (
        f"{line_of(CLAUDE_MD, m.group(0))} says {m.group(1)} tests; pytest collects {collected.group(1)}"
    )


# --- the README tables ---------------------------------------------------------------------


def _link_targets(text: str) -> list[str]:
    """Relative link targets, without the fragment. Web links and in-page anchors are not paths."""
    targets = re.findall(r"\]\(([^)\s]+)\)", text)
    return sorted({x.split("#")[0] for x in targets if not re.match(r"[a-z]+:|#", x)} - {""})


def _is_local_only(path: str) -> bool:
    return any(
        path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/") for p in NOT_IN_A_CLONE
    )


def test_every_relative_link_in_the_readme_resolves() -> None:
    text = README.read_text(encoding="utf-8")
    targets = _link_targets(text)
    assert len(targets) >= 10, (
        "the README has too few relative links for this test to mean anything"
    )
    broken = [
        f"{line_of(README, f']({t}')} links to {t}"
        for t in targets
        if not exists(t.replace("%20", " ")) and not _is_local_only(t.replace("%20", " "))
    ]
    assert not broken, "linked, and not a tracked path in this repository:\n  " + "\n  ".join(
        broken
    )


def test_the_readme_names_test_files_for_what_it_says_is_tested() -> None:
    """The maturity and failure tables are only as good as the tests they point at: the
    section must keep naming them, and every one named must exist and hold a test."""
    text = README.read_text(encoding="utf-8")
    start = text.index("## What runs today, and what is simulated")
    section = text[start : text.index("\n## ", start + 10)]
    tests = [t for t in _link_targets(section) if Path(t).name.startswith("test_")]
    assert tests, f"{line_of(README, 'What runs today')}: the section links to {tests} only"
    for path in tests:
        assert exists(path), f"{line_of(README, path)} names {path}, which is not in the repository"
        assert "def test_" in (REPO / path).read_text(encoding="utf-8"), f"{path} holds no test"


def test_the_readme_exit_codes_are_the_cli_exit_codes() -> None:
    from prototyper import cli

    text = README.read_text(encoding="utf-8")
    rows = re.findall(r"\bexits? (\d+)\b", text)
    assert rows, "the README no longer states an exit code; this test checks nothing"
    known = {v for k, v in vars(cli).items() if k.startswith("EXIT_") and isinstance(v, int)}
    unknown = sorted({int(n) for n in rows} - known)
    assert not unknown, (
        f"{line_of(README, f'exit {unknown[0]}')}: prototyper has no exit code {unknown}"
    )
