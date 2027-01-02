"""Import a scaffolded run's modules in a fresh interpreter, to show the copy is usable.

    modules = expected_imports(components, load_profile())
    import_skeleton(dest, modules)

`python -I` ignores PYTHONPATH and the working directory, `<dest>/src` is put first on
`sys.path`, and every imported module's file must lie under it, so a same-named package
elsewhere cannot satisfy the check. `-B` keeps bytecode files out of the run.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from manifest import Profile

_PROGRAM = """
import importlib, json, os, sys
src = os.path.realpath(sys.argv[1])
sys.path.insert(0, src)
done = []
for name in sys.argv[2:]:
    module = importlib.import_module(name)
    found = os.path.realpath(module.__file__)
    if not found.startswith(src + os.sep):
        sys.exit(f"{name} was imported from {found}, not from under {src}")
    done.append(name)
print(json.dumps(done))
"""


def expected_imports(components: Sequence[Mapping[str, Any]], profile: Profile) -> list[str]:
    """The module of every template file of every capability the components render or adapt."""
    names = {entry["capability"] for entry in components if entry["class"] != "write"}
    modules = {
        f"{profile[name].render_to}/{Path(path.removesuffix('.jinja')).stem}".replace("/", ".")
        for name in names
        for path in profile[name].template_paths
    }
    return sorted(modules)


def import_skeleton(dest: Path, modules: Sequence[str]) -> list[str]:
    """The modules imported from `<dest>/src`. Raises RuntimeError with stderr on failure."""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _PROGRAM, str(dest / "src"), *modules],
        cwd=dest,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"skeleton import failed in {dest}:\n{result.stderr}")
    return json.loads(result.stdout.splitlines()[-1])
