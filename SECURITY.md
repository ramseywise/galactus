# Security

## Reporting a problem

Report a vulnerability privately: open the repository's **Security** tab and choose
**Report a vulnerability**. Do not open a public issue.

Include what you found, how to reproduce it, and what it exposes. This is a
one-maintainer project with no service-level promise; expect a first reply within about a
week.

## What counts here

Galactus is a development tool that runs on your own machine. It has no hosted service. The
reports that matter most are:

- **Hooks and scripts that run commands** (`.claude/hooks/`, `tools/`): command injection, a
  guard that can be bypassed, or writing outside the project.
- **The project template** (`template/`, `copier.yaml`) rendering a project with an unsafe
  default, such as a secret in a tracked file or an open network binding.
- **Review agents or the review engine** (`review/`) treating text from the reviewed code as
  instructions.
- **A secret or private data in a tracked file.**
- **The build pipeline's trust boundaries**: see [docs/pipeline-threat-model.md](docs/pipeline-threat-model.md) for which are enforced by a test.

The systems under `runs/` are case studies, not maintained products. Report a problem in one
as an ordinary issue unless it exposes a secret.

## Supported versions

Only the `main` branch.
