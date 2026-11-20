"""Test-only entry point: the CLI with a scripted design node that can block on a file.

``BLOCK_DESIGN_IF`` names a file; while it exists, ``draft_design`` writes its pid to
``BLOCK_DESIGN_STARTED`` and sleeps, so a test can kill the process group inside the node.
Run as ``python tests/prototyper/resume_driver.py <cli args>`` with ``src`` on PYTHONPATH.
"""

import os
import sys
import time

from prototyper.cli import main
from prototyper.scripted import design_responder


def blocking_design(system: str, user: str) -> dict:
    gate = os.environ.get("BLOCK_DESIGN_IF")
    if gate and os.path.exists(gate):
        with open(os.environ["BLOCK_DESIGN_STARTED"], "w") as fh:
            fh.write(str(os.getpid()))
        time.sleep(120)
    return design_responder(system, user)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], script={"draft_design": blocking_design}))
