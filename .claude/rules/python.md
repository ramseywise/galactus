---
paths: ["**/*.py"]
---
# Python core (full spec: `.claude/specs/python.md`)

- `uv` only, never pip or poetry; Pydantic v2 for models and settings; ruff before committing
- Polars not pandas (exception: the template's `ml/` toolkit); Parquet for processed outputs
- `httpx` not `requests`; Pydantic models at API boundaries, not raw dicts
- No hardcoded paths, secrets or hyperparameters: config files or env vars only
- No stdlib `logging`, no `print()` in `src/` (see `.claude/specs/logging.md`)
- No mutable default arguments, no bare `except`, no network call without a timeout
- No unclosed resources: context managers or an explicit `.close()`
