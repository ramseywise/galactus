## Re-entry — running genesis again

The render is not a one-shot commitment. `.copier-answers.yml` in the generated
project is the **scaffold state**: it records every answer, and changing an
answer through copier is the only way components enter a repo after genesis —
never hand-copy template files in.

1. **Detect:** `.copier-answers.yml` present in the target → re-entry mode
   (Step 0). Read it; the recorded answers are the baseline. Interview only
   what's changing — usually a parked open question whose trigger fired
   ("first external consumer appeared" → `include_mcp_server=true`).
2. **Clean tree first:** `git -C <target> status` must be clean before
   re-rendering — copier conflicts on top of uncommitted work are
   unrecoverable. Hard-stop and ask the user to commit/stash otherwise.
3. **Execute:** `copier update -d <changed>=<value>` when the project was
   rendered from a tagged version; from a moving working tree,
   `copier copy --overwrite --vcs-ref HEAD --defaults -d <changed>=<value> . <target>`
   with the other answers carried from `.copier-answers.yml`. Conflict
   walkthroughs are `/template-update`'s job — hand off there when the diff
   touches user-edited files.
4. **Close the loop:** mark the parked DESIGN.md question/decision `Resolved`,
   and re-run `/gate-check` in the target if it tracks LIFECYCLE.md.

Re-entry is idempotent gap-filling: unchanged answers re-render to identical
files; only the flipped toggle's files appear.

**Adding a single capability to an already-rendered project?** Run
`/add-capability <x>` *in that project* instead of driving copier by hand — it's
the capability-named front door over this same mechanism (clean-tree gate,
`copier update -d`, close-the-loop → gate-check), with aliases `/add-rag`,
`/add-eval-metric`, `/add-integration`. This §Re-entry path is for the
template-author's cross-repo view; `/add-capability` is what ships into and runs
inside the generated project.
