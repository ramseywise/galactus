## Stage 8: Action (read-only default)

Report the verdict to the user. Do NOT run `gh pr review` unless explicitly authorized.

> "Verdict: **[verdict]**. Want me to submit this as a GH review?"

If authorized:
- `approve` → `gh pr review <number> --approve -b "<summary>"`
- `request_changes` → `gh pr review <number> --request-changes -b "<summary>"`
- `comment` → `gh pr review <number> --comment -b "<summary>"`

For plan-doc mode (no PR): append `## Review` section to plan doc, and set `Status:` to a
canonical enum member — `EXECUTED` + `Review: passed` when the verdict is `approve`,
`EXECUTED` + `Review: pending` otherwise, with `From: IN_PROGRESS` alongside (Stage 7).
Never write a free-text status.

A doc left at `EXECUTED` + `Review: pending` is *waiting*, not finished — re-invoking this
skill on it takes the Stage 0 resolution path to `COMPLETE`.
