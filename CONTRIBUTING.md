# Contributing to galactus

## What this project is

Galactus turns a software requirement into a reviewed, tested implementation inside a Claude
Code session: it interviews for the design, writes a plan a person approves, builds with
worker agents, and reviews with agents that cannot edit. The [README](README.md) says what
has been demonstrated and what has not.

Treat it as an experiment. The review engine, the template and the hooks have tests.
The pipeline skills change often, and the claim that it beats building unaided has
not been measured yet.

## What you can contribute

- **A benchmark case**: a task spec with a hidden test, especially one where an agent build
  fails.
- **Bug reports and fixes** for the review engine (`review/`), the template (`template/`,
  `copier.yaml`) and the hooks (`.claude/hooks/`).
- **A run report**: you used the template or the pipeline on your own project and can say
  what worked and what did not.
- **Corrections to the specs** under `.claude/specs/`, with a source.

## Run it locally

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest -q          # the whole repo; no network, no API key
uv run ruff check .
uv run ruff format --check .
make test                 # template path and catalog checks
make test-hooks           # shell tests for the hooks
```

These are the checks CI runs. To use the agent itself, open Claude Code in this directory;
the hooks only fire when the session is rooted here.

## Propose a change

1. Open an issue first, using a template. For a design change, say what problem it solves
   and what it would cost.
2. Branch from `main`. Keep the change to one topic.
3. Add or update a test. A hook change needs a shell test under the hooks' test folder; a
   template change must still render (`make test`).
4. Open a pull request with a summary and a `Closes #N` line for each issue.

## How it is reviewed

The maintainer reviews every pull request, and CI must pass. A change to a rule that a hook
or a schema enforces needs the enforcement changed with it, not only the prose.

Review can be slow. If a week passes with no reply, comment on the pull request.

## Licence

Contributions are accepted under the MIT licence. Read [LICENSING.md](LICENSING.md) before
adding anything you did not write.

## Conduct and security

See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) and [SECURITY.md](SECURITY.md).
