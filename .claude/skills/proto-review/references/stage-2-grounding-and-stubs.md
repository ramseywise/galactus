### Course grounding paths

If the plan doc is at or past `RESEARCHED` and has `### Course grounding`, every `used: course/<path>` must
resolve through `read_page`. An unresolved path is a finding with `merge_impact: important`, not a blocker. A doc
with no section, or with only the `Librarian: unavailable` line, is not flagged. If Librarian itself is unavailable, the check cannot run: say so in Plan Fidelity and raise no finding on the paths.

### Stub detection

Check key files for: `TODO`, `NotImplementedError`, `return None`, `pass` on critical
paths. Blocker if on critical path, warning otherwise.

Deviations become findings with `merge_impact: important` (justified deviation) or
`blocker` (unjustified omission).
