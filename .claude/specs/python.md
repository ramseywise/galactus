# Python Conventions

- `uv` only (`uv add`, `uv run`, `uv sync`) — never pip or poetry
- Pydantic v2 for all models and settings
- ruff for lint/format — run before committing
- pyright for type checking when configured per project
- `from __future__ import annotations` in all modules
- Type annotations on all function signatures
- f-strings over `.format()` or `%`

## Data

- **Polars not pandas** — lazy frames for large data, eager for small. **Exception: the
  template's `ml/` toolkit is pandas-native** (pandas in, numpy arrays to sklearn). Polars is
  preferred for ETL/ingest paths; do not mix frames within one module — convert at the boundary.
  `Conflict — resolved (CLAUDE.md order, step 1): this rule said "No pandas" with no exception,
  while the operator decision of 2026-08-10 (plan 2026-08-10-ml-capability-parity.md, Open
  Question 7, "RESOLVED 2026-08-10 — pandas") chose pandas for the template's ml/. The dated
  user decision wins; the Polars rule stands everywhere outside ml/.`
- **DuckDB** for local analytics and joins — avoid loading full tables into memory
- Parquet for cached intermediate data; never CSV for processed outputs
- Column names: `snake_case`

## API / IO

- `httpx` not `requests`; async-first for I/O
- Always close connections (context managers or explicit `.close()`)
- Pydantic models at API boundaries, not raw dicts

## Don'ts (the review dimensions check these as findings, not just prose)

- No hardcoded paths, secrets, or hyperparameters — config files / env vars only
- No pandas (except in the template's `ml/` toolkit, see Data above), no stdlib `logging`, no `print()` in `src/` (logging: see `logging.md`)
- No mutable default arguments
- No bare `except` clauses (or `except Exception: pass` that swallows failures)
- No network call without a timeout (`httpx` client/request timeout)
- No unclosed resources — use context managers or explicit `.close()`
- No notebooks committed with output cells
