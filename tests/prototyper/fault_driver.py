"""Test-only entry point: the CLI on a priced scripted port, killed inside a node.

``draft_requirements`` answers its first call with a reply that is paid for and fails the
requirements check, so the node makes its repair call; on that second call the process sends
itself SIGKILL. The first charge is then in the spend ledger and in no checkpoint.
Run as ``python tests/prototyper/fault_driver.py <cli args>`` with ``src`` and the repo root on
PYTHONPATH.
"""

import os
import signal
import sys

from prototyper import cli as cli_mod
from tests.prototyper.test_spend_resume import BAD, PricedScripted


def die_on_the_second_call():
    calls = {"n": 0}

    def responder(system: str, user: str) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            return BAD
        os.kill(os.getpid(), signal.SIGKILL)
        raise AssertionError("unreachable")

    return responder


if __name__ == "__main__":
    cli_mod.ScriptedModelPort = PricedScripted
    script = {"draft_requirements": die_on_the_second_call()}
    sys.exit(cli_mod.main(sys.argv[1:], script=script))
