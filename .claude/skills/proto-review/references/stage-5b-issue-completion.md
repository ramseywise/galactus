# Stage 5b: Issue completion (when the work has an issue)

A review that passes the code and never opens the issue is how a PR merges with work left
over. Find the issue number (the plan doc, the branch name, the PR's closing reference);
with none, write "no issue" in the DoD section and skip this.

```bash
uv run --project ~/workspace/guacamayo telemetry --issue-ready <N> --repo <repo> --criteria
```

It prints the issue's done items, its Verify command and every unticked checkbox in the
body. Mark each item `met` (with the evidence: a `file:line` in the diff, a test that asserts
it, or command output from this run), `unmet`, or `not-checked` (visible only after merge or
deploy; say what would check it). Run the Verify command and record its exit code. Code that
looks as if it would work is not evidence. Exit 1 from the command means the issue does not
say when it is done: report that as an `important` finding.

Each `unmet` item is an `important` finding. End with exactly one link line, for the commit
message and the PR body: `Closes #<N>` when every item is `met` and Verify passed, otherwise
`Part of #<N>` followed by the remaining items.
