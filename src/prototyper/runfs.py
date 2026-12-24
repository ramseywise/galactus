"""Run-directory writes behind a path guard.

Every write resolves its target (symlinks followed, ``..`` collapsed) and raises
``OutsideRunDir`` unless the result is inside the run directory root. No function here
takes a path under ``.claude/``, ``template/`` or ``copier.yaml``; reads of canon go only
through ``sections.py``.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SPEND_LEDGER = "spend.ledger"
_LEDGER_END = ";"


class OutsideRunDir(ValueError):
    """A write target resolved to somewhere outside the run directory."""


class RunWriteError(OSError):
    """A write inside the run directory failed (disk full, read-only, ...). The message names
    the file, which a bare ``OSError`` from a file object does not."""


def _named(target: Path, err: OSError) -> RunWriteError:
    return RunWriteError(f"cannot write {target}: {err.strerror or err}")


class RunDir:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()

    def _resolve(self, rel: str | Path) -> Path:
        target = (self.root / rel).resolve()
        if target != self.root and not target.is_relative_to(self.root):
            raise OutsideRunDir(f"{rel!s} resolves outside the run directory {self.root}")
        return target

    def path(self, rel: str | Path) -> Path:
        """A guarded path for reading or passing on; does not create anything."""
        return self._resolve(rel)

    def write_text(self, rel: str | Path, text: str) -> Path:
        """Write temp-then-rename so a kill never leaves a half-written file."""
        return self.write_bytes(rel, text.encode("utf-8"))

    def write_bytes(self, rel: str | Path, data: bytes) -> Path:
        """Temp-then-rename, byte-exact (no newline translation)."""
        target = self._resolve(rel)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
        except OSError as err:
            raise _named(target, err) from err
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, target)
        except BaseException as err:
            # the half-written temp file goes; the target is the previous whole file, or absent
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            if isinstance(err, OSError):
                raise _named(target, err) from err
            raise
        return target

    def write_json(self, rel: str | Path, obj: Any) -> Path:
        return self.write_text(rel, json.dumps(obj, indent=2, sort_keys=True) + "\n")

    def append_line(self, rel: str | Path, line: str) -> Path:
        """Append one line. If the file ends mid-line (a write torn by a kill), start a new
        line first so this record never fuses onto the fragment."""
        target = self._resolve(rel)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a+b") as fh:
                fh.write(torn_tail_lead(fh) + line.rstrip("\n").encode("utf-8") + b"\n")
        except OSError as err:
            raise _named(target, err) from err
        return target

    def record_spend(self, cost: float) -> None:
        """Append one charge to the spend ledger, durable the moment the call is paid for.

        A record is ``<repr(float)>;`` plus a newline. The ``;`` marks it complete, so a
        truncated number ("0.12" of "0.123456") is never read as a smaller valid charge.
        """
        self.append_line(SPEND_LEDGER, repr(float(cost)) + _LEDGER_END)

    def spend_total(self) -> float:
        """Sum of the complete ledger records.

        A line without the ``;`` terminator is a torn write and is skipped. That loses the
        torn charge itself (it was never fully recorded; the checkpoint term of the resume
        seed may still cover it) but, because ``append_line`` starts a fresh line after a
        torn tail, it can never hide a later charge.
        """
        path = self._resolve(SPEND_LEDGER)
        if not path.is_file():
            return 0.0
        total = 0.0
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.endswith(_LEDGER_END):
                continue
            try:
                cost = float(line[: -len(_LEDGER_END)])
            except ValueError:
                continue
            # record_spend writes repr(float), so "nan;"/"inf;" parse; one such line would
            # make the total NaN and switch the ceiling off. A charge is never negative.
            if not math.isfinite(cost) or cost < 0:
                continue
            total += cost
        return total

    def scaffold_tmp(self) -> Path:
        tmp = self._resolve("scaffold.tmp")
        tmp.mkdir(parents=True, exist_ok=True)
        return tmp

    def promote_scaffold(self) -> Path:
        """Rename ``scaffold.tmp`` to ``scaffold``, replacing a previous render.

        The old ``scaffold`` is moved aside inside the run directory first and put back if
        the rename fails, so a failed re-render never destroys the last good scaffold.
        """
        src = self._resolve("scaffold.tmp")
        dst = self._resolve("scaffold")
        aside = self._resolve("scaffold.old")
        self.recover_scaffold()
        moved = False
        try:
            if dst.exists() or dst.is_symlink():
                os.rename(dst, aside)
                moved = True
            os.rename(src, dst)
        except BaseException:
            if moved and not dst.exists():
                os.rename(aside, dst)
            raise
        self._remove(aside)
        return dst

    def recover_scaffold(self) -> None:
        """Finish a promotion that a kill interrupted, before anything else touches it.

        ``scaffold.old`` only exists while a promotion is under way. If it is there and
        ``scaffold`` is not, the process died between the two renames and the aside is the
        last good scaffold: put it back. If both are there, the new scaffold is in place and
        the aside is debris: remove it.
        """
        dst = self._resolve("scaffold")
        aside = self._resolve("scaffold.old")
        if not (aside.exists() or aside.is_symlink()):
            return
        if dst.exists() or dst.is_symlink():
            self._remove(aside)
        else:
            os.rename(aside, dst)

    @staticmethod
    def _remove(path: Path) -> None:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()

    def remove_stale_tmp(self) -> None:
        self._remove(self._resolve("scaffold.tmp"))


def torn_tail_lead(fh: Any) -> bytes:
    """A newline if the binary append-mode file `fh` ends mid-line, else nothing."""
    fh.seek(0, os.SEEK_END)
    if fh.tell() == 0:
        return b""
    fh.seek(-1, os.SEEK_END)
    return b"" if fh.read(1) == b"\n" else b"\n"


def default_run_dir(repo_root: Path | str, slug: str, run_id: str) -> Path:
    return Path(repo_root) / "designs" / f"{slug}-{run_id}"


def make_slug(prd_path: Path | str) -> str:
    stem = Path(prd_path).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:40].strip("-")
    return slug or "prd"


def make_run_id(now: datetime, prd_sha256: str) -> str:
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{prd_sha256[:8]}"
