"""Test-only entry point: the CLI on a priced scripted port, with one fault armed.

Run as ``python tests/prototyper/fault_driver.py <cli args>`` with ``src`` and the repo root on
PYTHONPATH. The fault is chosen by one environment variable; with none set it is the first:

- (default) ``draft_requirements`` answers its first call with a reply that is paid for and
  fails the requirements check, so the node makes its repair call; on that second call the
  process sends itself SIGKILL. The first charge is in the spend ledger and in no checkpoint.
- ``FAULT_KILL_AT_DONE=<node>``: SIGKILL where that work node reports done, which is after its
  artifact is on disk and before the node returns, so before its checkpoint. Every draft the
  process writes carries ``MARK``, so a test can tell its output from a later process's.
- ``FAULT_KILL_IN_CHECKPOINT=<node>``: SIGKILL inside the checkpoint write that follows that
  node, after the INSERT and before the commit. That node's draft carries ``MARK`` too.
- ``FAULT_HOLD=<node>`` with ``FAULT_HOLD_DIR``: the node's model call creates ``entered`` in
  that directory and waits for ``go`` to appear, so a test can act while the run is mid-node.
"""

import os
import signal
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from prototyper import cli as cli_mod
from prototyper.scripted import default_script
from prototyper.trace import Tracer
from tests.prototyper.test_spend_resume import BAD, PricedScripted

MARK = "Written by the process that was killed."
HOLD_SECONDS = 30


def _die():
    os.kill(os.getpid(), signal.SIGKILL)
    raise AssertionError("unreachable")


def die_on_the_second_call():
    calls = {"n": 0}

    def responder(system: str, user: str) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            return BAD
        _die()

    return responder


def marked(responder):
    def wrapped(system: str, user: str) -> dict:
        reply = dict(responder(system, user))
        reply["markdown"] = reply["markdown"].rstrip("\n") + f"\n\n{MARK}\n"
        return reply

    return wrapped


def kill_at_done(node: str) -> dict:
    real = Tracer.done

    def done(self, name, **fields):
        if name == node:
            _die()
        return real(self, name, **fields)

    Tracer.done = done
    script = default_script()
    return {k: marked(script[k]) for k in ("draft_requirements", "draft_design")}


# The first state key each node writes: it marks the checkpoint that follows the node.
FIRST_KEY = {"draft_requirements": "requirements_path"}


def kill_in_checkpoint_after(node: str) -> dict:
    """Checkpoints are written on a background thread, some time after the node returns, so
    the one to die in is picked by what it holds and not by when it is written."""
    key = FIRST_KEY[node]
    real_put = SqliteSaver.put

    @contextmanager
    def dying_cursor(saver):
        # Held as the real cursor holds it: without the lock, put_writes on the other thread
        # can commit the shared connection between this INSERT and the kill.
        with saver.lock:
            saver.setup()
            yield saver.conn.cursor()  # the INSERT runs on this cursor
            _die()  # and the commit never does

    def put(self, config, checkpoint, *args, **kwargs):
        if key in checkpoint.get("channel_values", {}):
            real_cursor, me = self.cursor, threading.get_ident()

            def cursor(transaction=True):  # only this thread's write dies
                if threading.get_ident() == me:
                    return dying_cursor(self)
                return real_cursor(transaction)

            self.cursor = cursor
        return real_put(self, config, checkpoint, *args, **kwargs)

    SqliteSaver.put = put
    # The kill can land after the node's writes are stored, and then the resume keeps this
    # process's draft instead of rerunning the node: the draft must carry MARK to be told apart.
    return {node: marked(default_script()[node])}


def hold_in(node: str, where: Path) -> dict:
    real = default_script()[node]

    def responder(system: str, user: str) -> dict:
        (where / "entered").touch()
        deadline = time.monotonic() + HOLD_SECONDS
        while not (where / "go").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return real(system, user)

    return {node: responder}


def armed_script() -> dict:
    env = os.environ
    if env.get("FAULT_KILL_AT_DONE"):
        return kill_at_done(env["FAULT_KILL_AT_DONE"])
    if env.get("FAULT_KILL_IN_CHECKPOINT"):
        return kill_in_checkpoint_after(env["FAULT_KILL_IN_CHECKPOINT"])
    if env.get("FAULT_HOLD"):
        return hold_in(env["FAULT_HOLD"], Path(env["FAULT_HOLD_DIR"]))
    return {"draft_requirements": die_on_the_second_call()}


if __name__ == "__main__":
    cli_mod.ScriptedModelPort = PricedScripted
    sys.exit(cli_mod.main(sys.argv[1:], script=armed_script()))
