"""Text-turn voice surface (opt in: agent_surface=voice).

Typed turns in, typed turns out: the graph takes no audio and there is no duplex session.
`audio.py` holds per-turn speech seams a caller may use; nothing here calls them.
Three pieces, each pure and model-free, plus a small graph that wires them:

- envelope.py  the four turn types the model may emit, parsed strictly
- guard.py     the tool guard: allow-list, argument checks, caps, refusals as values
- confirm.py   a draft with a version and hash, and a confirm gate bound to both

The confirm is the caller's own yes. It answers "is this what I heard", not "may this
action happen": an external or destructive write still needs the approval gate.
"""
