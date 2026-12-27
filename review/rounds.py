"""Review round policy as a pure function over a history list.

The skills used to say "max 3 review rounds" and leave the counting to the model. This is
the count. `round_decision` reads the history and returns what to do next.

An entry is `{"round": int, "verdict": str, "blockers": [{"reporter": str, "file": str}],
"kind": "fix" | "insufficient_context"}`. `kind: insufficient_context` is a re-dispatch of
a dimension that did not report; it uses no round and is ignored by every rule below.

Ordered rules, first match wins, over the latest counted (`fix`) entry:

1. no blockers in it: `pass`
2. a blocker theme that already appeared in an earlier counted round: `escalate`
   (`recurrence`). A theme is `(reporter, file)`: coarse on purpose, so it errs toward
   handing the problem to a person and never toward another automatic fix.
3. three or more counted rounds: `escalate` (`cap`)
4. otherwise: `iterate`

The corrective round inside a single review (entered once, never re-entered) is not
modelled here; it stays prose in `proto-review`.

Bad input raises `ValueError`; the CLI maps that to exit 2, and a caller treats exit 2 as
`escalate`, never as `iterate`.
"""

from __future__ import annotations

KINDS = ("fix", "insufficient_context")
MAX_FIX_ROUNDS = 3


def _theme(blocker: object) -> tuple[str, str]:
    if not isinstance(blocker, dict):
        raise ValueError(f"blocker must be an object, got {type(blocker).__name__}")
    reporter, file = blocker.get("reporter"), blocker.get("file")
    if not isinstance(reporter, str) or not isinstance(file, str) or not reporter or not file:
        raise ValueError("blocker needs non-empty string 'reporter' and 'file'")
    return reporter, file


def _check(history: object) -> list[dict]:
    if not isinstance(history, list):
        raise ValueError(f"history must be a list, got {type(history).__name__}")
    if not history:
        raise ValueError("history is empty")
    for i, e in enumerate(history):
        if not isinstance(e, dict):
            raise ValueError(f"entry {i} must be an object")
        if isinstance(e.get("round"), bool) or not isinstance(e.get("round"), int):
            raise ValueError(f"entry {i}: 'round' must be an integer")
        if e.get("kind") not in KINDS:
            raise ValueError(f"entry {i}: 'kind' must be one of {KINDS}")
        if not isinstance(e.get("verdict"), str):
            raise ValueError(f"entry {i}: 'verdict' must be a string")
        blockers = e.get("blockers")
        if not isinstance(blockers, list):
            raise ValueError(f"entry {i}: 'blockers' must be a list")
        for b in blockers:
            _theme(b)
    return history


def round_decision(history: object) -> dict:
    entries = _check(history)
    counted = [e for e in entries if e["kind"] == "fix"]
    if not counted:
        return {"action": "iterate", "reason": "no-counted-rounds", "fix_rounds": 0}
    current = counted[-1]
    n = len(counted)
    if not current["blockers"]:
        return {"action": "pass", "reason": "no-blockers", "fix_rounds": n}
    earlier = {_theme(b) for e in counted[:-1] for b in e["blockers"]}
    repeated = sorted({_theme(b) for b in current["blockers"]} & earlier)
    if repeated:
        return {
            "action": "escalate",
            "reason": "recurrence",
            "fix_rounds": n,
            "themes": [{"reporter": r, "file": f} for r, f in repeated],
        }
    if n >= MAX_FIX_ROUNDS:
        return {"action": "escalate", "reason": "cap", "fix_rounds": n}
    return {"action": "iterate", "reason": "blockers-remain", "fix_rounds": n}
