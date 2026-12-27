"""Fixtures for the build and ledger tests. Everything lives in tmp_path; nothing is real.

The clock is faked (`build._now`), the state directory, hidden directory and records
directory are temp directories, and the working directory is a `git init` in a temp
directory (a build's `--cwd` must be a real git top level). Spend is written as synthetic
transcript lines that price exactly (sonnet output tokens, zero cache tokens).
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tools.benchmark import build, harness
from tools.benchmark.tests.helpers import assistant, user, write_jsonl

MODEL = "claude-sonnet-5-5"
OTHER_MODEL = "claude-fixture-unpriced-9"
CAP = 1_000_000  # one USD
CEILING = 10_000_000  # ten USD
T0 = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def at(self, hour: int, minute: int = 0) -> None:
        self.now = datetime(2026, 12, 10, hour, minute, tzinfo=UTC)


class Tty:
    """A stand-in for stdin: `isatty()` and `readline()` only."""

    def __init__(self, *lines: str, tty: bool = True) -> None:
        self._lines = list(lines)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        return (self._lines.pop(0) + "\n") if self._lines else ""


def accepted_scorer(*_args: Any, **_kw: Any) -> harness.Acceptance:
    return harness.Acceptance(True, 5, "clean", (), 1, None)


@dataclass
class Env:
    state: Path
    repo: Path
    projects: Path
    records: Path
    hidden: Path
    clock: Clock
    monkeypatch: pytest.MonkeyPatch
    _files: int = field(default=0)

    @property
    def cwd(self) -> str:
        return str(self.repo.resolve())

    # ---- running the CLI ----
    def run(self, *argv: str, stdin: Any = None, scorer: Any = None) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = build.main(list(argv), stdin=stdin, scorer=scorer)
        return code, out.getvalue() + err.getvalue()

    def approve(
        self,
        ceiling: str = "10",
        cap: str = "1",
        estimate: str = "est1",
        typed: tuple[str, ...] = (),
    ) -> tuple[int, str]:
        lines = typed or (ceiling, cap)
        return self.run(
            "approve",
            "--ceiling-usd",
            ceiling,
            "--cap-usd",
            cap,
            "--estimate-id",
            estimate,
            stdin=Tty(*lines),
        )

    def start(
        self, task: str = "t1", arm: str = "pipeline", build_id: str | None = None, **opts: str
    ) -> tuple[int, str]:
        argv = [
            "start",
            task,
            arm,
            "--projects-dir",
            opts.get("projects_dir", str(self.projects)),
            "--cwd",
            opts.get("cwd", self.cwd),
        ]
        if build_id:
            argv += ["--build-id", build_id]
        return self.run(*argv)

    def end(self, build_id: str) -> tuple[int, str]:
        return self.run("end", build_id)

    def finish(self, build_id: str, *extra: str, scorer: Any = None) -> tuple[int, str]:
        return self.run("finish", build_id, *extra, scorer=scorer)

    def abort(self, build_id: str, reason: str = "fixture reason") -> tuple[int, str]:
        return self.run("abort", build_id, "--reason", reason)

    def remeasure(
        self, build_id: str, until: str = "2026-12-10T12:00:00+00:00", **opts: str
    ) -> tuple[int, str]:
        return self.run(
            "remeasure",
            build_id,
            "--until",
            until,
            "--projects-dir",
            opts.get("projects_dir", str(self.projects)),
            "--cwd",
            opts.get("cwd", self.cwd),
        )

    def acknowledge(self, build_id: str, usd: str, typed: str | None = None) -> tuple[int, str]:
        return self.run(
            "acknowledge", build_id, "--usd", usd, stdin=Tty(usd if typed is None else typed)
        )

    def amend(self, *argv: str, typed: tuple[str, ...] = ()) -> tuple[int, str]:
        return self.run("amend", *argv, stdin=Tty(*typed))

    # ---- fixture spend ----
    def spend(
        self,
        hour: int,
        minute: int,
        micro: int,
        model: str = MODEL,
        cwd: str | None = None,
        usage: dict[str, int] | None = None,
        session: str | None = None,
    ) -> Path:
        """One assistant call stamped at hour:minute that prices to exactly `micro`."""
        assert micro % 10 == 0
        self._files += 1
        number = self._files
        body = usage or {
            "input_tokens": 0,
            "output_tokens": micro // 10,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        }
        records = [
            user("go", minute=minute, cwd=cwd or self.cwd, session=session or f"s{number}")
            | {"timestamp": f"2026-12-10T{hour:02d}:{minute:02d}:00Z"},
            assistant(
                message_id=f"m{number}",
                minute=minute,
                hour=hour,
                cwd=cwd or self.cwd,
                session=session or f"s{number}",
                usage=body,
                model=model,
            ),
        ]
        return write_jsonl(self.projects / f"{number}.jsonl", records)

    def spend_bad_line(self, hour: int, minute: int) -> None:
        """Spend plus one unparseable line: every metric becomes LINES_SKIPPED."""
        path = self.spend(hour, minute, 100_000)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("{not json\n")

    # ---- reading state ----
    def ledger_bytes(self) -> bytes:
        return (self.state / "ledger.jsonl").read_bytes()

    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(x) for x in self.ledger_bytes().decode().splitlines()]

    def settles(self, build_id: str | None = None) -> list[dict[str, Any]]:
        return [
            x
            for x in self.lines()
            if x["type"] == "settle" and (build_id is None or x["id"] == build_id)
        ]

    def ledger(self) -> build.Ledger:
        return build.load_ledger(self.state)

    def marker_bytes(self) -> bytes:
        return (self.state / "marker.json").read_bytes()

    def has_marker(self) -> bool:
        return (self.state / "marker.json").exists()

    def record(self, build_id: str) -> dict[str, Any]:
        return json.loads((self.records / f"{build_id}.json").read_text(encoding="utf-8"))

    def write_estimate(
        self, estimate_id: str, status: str = "priced", micro: int = 500_000
    ) -> None:
        folder = self.state / "estimates"
        folder.mkdir(exist_ok=True)
        (folder / f"{estimate_id}.json").write_text(
            json.dumps({"status": status, "largest_session_micro_usd": micro}), encoding="utf-8"
        )

    # ---- one complete, measured build ----
    def build_through_end(
        self, build_id: str = "b1", start: tuple[int, int] = (10, 0), spend_micro: int = 300_000
    ) -> None:
        self.clock.at(*start)
        assert self.start(build_id=build_id)[0] == 0
        self.spend(start[0], start[1] + 5, spend_micro)
        self.clock.at(start[0], start[1] + 30)
        assert self.end(build_id)[0] == 0

    def build_done(
        self, build_id: str = "b1", start: tuple[int, int] = (10, 0), spend_micro: int = 300_000
    ) -> None:
        self.build_through_end(build_id, start, spend_micro)
        assert self.finish(build_id, "--not-accepted")[0] == 0


CLEAN_SOURCE = {"commit": "a" * 40, "dirty": False, "dirty_paths": []}


def make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, approved: bool = True) -> Env:
    state = tmp_path / "state"
    repo = tmp_path / "repo"
    projects = tmp_path / "projects"
    records = tmp_path / "records"
    hidden = tmp_path / "hidden-fixture-dir"
    for folder in (state, repo, projects, hidden):
        folder.mkdir()
    (hidden / harness.SALT_NAME).write_bytes(b"s" * 32)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    monkeypatch.setenv(build.STATE_ENV, str(state))
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(harness.HIDDEN_ENV, str(hidden))
    clock = Clock()
    monkeypatch.setattr(build, "_now", clock)
    monkeypatch.setattr(build, "DEFAULT_OUT_DIR", records)
    # The live tree is dirty during a build session: inject a clean harness source.
    monkeypatch.setattr(build, "checkout_source", lambda *a, **k: dict(CLEAN_SOURCE))
    env = Env(state, repo, projects, records, hidden, clock, monkeypatch)
    env.write_estimate("est1")
    if approved:
        code, out = env.approve()
        assert code == 0, out
    return env
