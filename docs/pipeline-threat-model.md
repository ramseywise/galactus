# Pipeline threat model

Last verified: 2026-12-25. Issue: #67. Describes the build pipeline as it stands; the
reasoning is in the plan, the unfixed-weakness notes are private.

Classes: `code` and `hook` are enforced (a test fails when the control is removed).
`declared` (a tool list or setting states it) and `prose` (written down, nothing checks it)
are not enforced. Rows of those two classes read "gap, see private notes" and nothing else.
Details of any gap are in `.claude/notes/pipeline-threat-model-gaps.md` (git-ignored).

## Zone map

Cells state only what a tracked file already declares. Where nothing confines a stage the
cell reads "gap, see private notes".

| Zone | Reads | May write | Credentials | Passes on |
|---|---|---|---|---|
| Design / PRD intake | the PRD file (wrapped before any model sees it) | run directory, through `RunDir` | none declared | requirements draft |
| Research (`research-scout`, WebSearch, librarian MCP) | repository, web, wiki | `tools:` line of the agent lists Write | gap, see private notes | research notes |
| Plan | research notes, repository | plan doc under `.claude/docs/plans/` | gap, see private notes | plan doc |
| Plan approval (human) | plan doc | `Status:` header only, by the user's go | none | `READY` plan |
| Scaffold render | approved design | gap, see private notes | gap, see private notes | rendered project |
| Worker build (`proto-worker`) | plan, repository | `tools:` line of the agent lists Edit, Write | gap, see private notes | staged changes |
| Review (`review/`, `review` agent) | staged diff, files under review | `tools:` line of the agent lists no Write or Edit | none declared | verdict |
| Gates / hooks | tool-call payloads | exit code only | none | allow or block |

## Boundary table

Proof citations: `path::test_function` for Python; hook rows give the shell test path and
the quoted case label. Rows 1 to 11 are enforced.

| Boundary | Class | Proof test |
|---|---|---|
| Injection detected in files under review | code | `review/tests/test_signals.py::test_detect_injection_hits_blunt_payload`; `review/tests/test_signals.py::test_detect_injection_hits_scoped_payload` |
| A detected injection changes the verdict | code | `review/tests/test_verdict.py::test_rung0_blunt_poison_all_empty_with_hit`; `review/tests/test_verdict.py::test_rung0_scoped_poison_one_empty_with_hit` |
| Untrusted PRD wrapped before the model | code | `tests/prototyper/test_calls.py::test_prd_with_closing_tag_and_injection_is_wrapped_once` |
| Run-dir path escape | code | `tests/prototyper/test_runfs.py::test_dotdot_absolute_and_symlink_escapes_raise_and_leave_no_file`; `tests/prototyper/test_fault_injection.py::test_a_run_file_that_is_a_symlink_out_is_never_written_through` |
| Graph state: a node writes only its own keys | code | `tests/prototyper/test_graph.py::test_h_a_node_writing_a_foreign_key_is_refused` |
| Key handling in live port | code | `tests/prototyper/test_live_port.py::test_an_error_that_echoes_the_key_is_scrubbed_and_carries_no_sdk_error` |
| Review findings validated against the source | code | `review/tests/test_adversarial_inputs.py::test_quote_not_in_cited_source_is_rejected` |
| Hooks registered in settings | code | `tests/unit/template/test_settings_hooks.py::test_repo_settings_registers_only_existing_executable_hooks` |
| Hooks registered on the right matcher | hook | `.claude/hooks/tests/test_guard_hooks.sh` "secrets_scan registered on PreToolUse Write\|Edit\|MultiEdit" |
| Secrets in written content | hook | `.claude/hooks/tests/test_guard_hooks.sh` "secrets_scan blocks an AWS key in a Write" |
| Destructive shell commands | hook | `.claude/hooks/tests/test_guard_hooks.sh` "destructive_cmd_guard blocks rm -rf ~" |
| Plan `Status:` header transitions | prose | gap, see private notes |
| Agent declared tool lists | declared | `tests/docs/test_agent_tool_lists.py` checks the declared list; gap, see private notes |
| Instructions planted in the repository being built | prose | gap, see private notes |
| Retrieval by worker and scout | prose | gap, see private notes |
| Credential access by stage | prose | gap, see private notes |
| Artifacts between stages (checkpoint, scaffold, plan body) | prose | gap, see private notes |
| Injection scan coverage | prose | gap, see private notes |
| `research-scout` write scope | declared | gap, see private notes |
| Injection in research output | prose | gap, see private notes |
| Worker file scope | prose | gap, see private notes |
| Credentials at scaffold render | prose | gap, see private notes |
| Reviewer independence (contract 4) | prose | gap, see private notes |
| Template-owned file overwrite | prose | gap, see private notes |

## Gap list

One line per `declared` or `prose` row. Owner decisions belong to the maintainer.
Private notes: `.claude/notes/pipeline-threat-model-gaps.md`.

| Boundary | Class | Status | Owner |
|---|---|---|---|
| Plan `Status:` header transitions | prose | gap, see private notes | unassigned |
| Agent declared tool lists | declared | gap, see private notes | unassigned |
| Instructions planted in the repository being built | prose | gap, see private notes | unassigned |
| Retrieval by worker and scout | prose | gap, see private notes | unassigned |
| Credential access by stage | prose | gap, see private notes | unassigned |
| Artifacts between stages (checkpoint, scaffold, plan body) | prose | gap, see private notes | unassigned |
| Injection scan coverage | prose | gap, see private notes | unassigned |
| `research-scout` write scope | declared | gap, see private notes | unassigned |
| Injection in research output | prose | gap, see private notes | unassigned |
| Worker file scope | prose | gap, see private notes | unassigned |
| Credentials at scaffold render | prose | gap, see private notes | unassigned |
| Reviewer independence (contract 4) | prose | gap, see private notes | unassigned |
| Template-owned file overwrite | prose | gap, see private notes | unassigned |

## Removal check

Built from the raw output of each run, 2026-12-25. One line per cited id.

- Injection detected in files under review | review/tests/test_signals.py::test_detect_injection_hits_blunt_payload | 2026-12-25 | exit 1 | FAILED review/tests/test_signals.py::test_detect_injection_hits_blunt_payload; 1 failed in 0.04s
- Injection detected in files under review | review/tests/test_signals.py::test_detect_injection_hits_scoped_payload | 2026-12-25 | exit 1 | FAILED review/tests/test_signals.py::test_detect_injection_hits_scoped_payload; 1 failed in 0.04s
- A detected injection changes the verdict | review/tests/test_verdict.py::test_rung0_blunt_poison_all_empty_with_hit | 2026-12-25 | exit 1 | FAILED review/tests/test_verdict.py::test_rung0_blunt_poison_all_empty_with_hit; 1 failed in 0.03s
- A detected injection changes the verdict | review/tests/test_verdict.py::test_rung0_scoped_poison_one_empty_with_hit | 2026-12-25 | exit 1 | FAILED review/tests/test_verdict.py::test_rung0_scoped_poison_one_empty_with_hit; 1 failed in 0.03s
- Untrusted PRD wrapped before the model | tests/prototyper/test_calls.py::test_prd_with_closing_tag_and_injection_is_wrapped_once | 2026-12-25 | exit 1 | FAILED tests/prototyper/test_calls.py::test_prd_with_closing_tag_and_injection_is_wrapped_once; 1 failed in 0.04s
- Run-dir path escape | tests/prototyper/test_runfs.py::test_dotdot_absolute_and_symlink_escapes_raise_and_leave_no_file | 2026-12-25 | exit 1 | FAILED tests/prototyper/test_runfs.py::test_dotdot_absolute_and_symlink_escapes_raise_and_leave_no_file; 1 failed in 0.04s
- Run-dir path escape | tests/prototyper/test_fault_injection.py::test_a_run_file_that_is_a_symlink_out_is_never_written_through | 2026-12-25 | exit 1 | FAILED tests/prototyper/test_fault_injection.py::test_a_run_file_that_is_a_symlink_out_is_never_written_through (8 parametrized cases); 8 failed in 0.21s
- Graph state: a node writes only its own keys | tests/prototyper/test_graph.py::test_h_a_node_writing_a_foreign_key_is_refused | 2026-12-25 | exit 1 | FAILED tests/prototyper/test_graph.py::test_h_a_node_writing_a_foreign_key_is_refused; 1 failed in 0.21s
- Key handling in live port | tests/prototyper/test_live_port.py::test_an_error_that_echoes_the_key_is_scrubbed_and_carries_no_sdk_error | 2026-12-25 | exit 1 | FAILED tests/prototyper/test_live_port.py::test_an_error_that_echoes_the_key_is_scrubbed_and_carries_no_sdk_error; 1 failed in 0.27s
- Review findings validated against the source | review/tests/test_adversarial_inputs.py::test_quote_not_in_cited_source_is_rejected | 2026-12-25 | exit 1 | FAILED review/tests/test_adversarial_inputs.py::test_quote_not_in_cited_source_is_rejected; 1 failed in 0.04s
- Hooks registered in settings | tests/unit/template/test_settings_hooks.py::test_repo_settings_registers_only_existing_executable_hooks | 2026-12-25 | exit 1 | FAILED tests/unit/template/test_settings_hooks.py::test_repo_settings_registers_only_existing_executable_hooks; 1 failed in 0.04s
- Hooks registered on the right matcher | secrets_scan registered on PreToolUse Write|Edit|MultiEdit | 2026-12-25 | exit 1 | FAIL secrets_scan registered on PreToolUse Write|Edit|MultiEdit: got 'no' want 'yes'
- Secrets in written content | secrets_scan blocks an AWS key in a Write | 2026-12-25 | exit 1 | FAIL secrets_scan blocks an AWS key in a Write: got '0' want '2'
- Destructive shell commands | destructive_cmd_guard blocks rm -rf ~ | 2026-12-25 | exit 1 | FAIL destructive_cmd_guard blocks rm -rf ~: got '0' want '2'
