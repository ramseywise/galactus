#!/usr/bin/env python3
"""Run a command; print one line on success, the full output on failure.

Usage: quiet.py LABEL COMMAND [ARGS...]

A passing check is noise in an agent's context window; a failing one needs every line.
Exit status is the command's own. Set VERBOSE=1 to stream the full output either way.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: quiet.py LABEL COMMAND [ARGS...]", file=sys.stderr)
        return 2
    label, cmd = argv[0], argv[1:]
    if os.environ.get("VERBOSE") == "1":
        return subprocess.call(cmd)
    start = time.monotonic()
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.returncode == 0:
        print(f"ok: {label} ({time.monotonic() - start:.1f}s)")
    else:
        sys.stdout.write(proc.stdout)
        print(f"FAILED: {label} (exit {proc.returncode})")
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
