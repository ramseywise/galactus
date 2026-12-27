---
paths: ["tests/**", "**/tests/**"]
---
# Tests (verification ladder: `.claude/specs/verification.md`)

- Every new check carries a break-it case: remove the guarded thing and watch it fail
- A new test directory under `runs/` goes in `testpaths` in `pyproject.toml`; omitted, it
  collects zero tests, which reads exactly like passing
- ML toolkit tests need a basename no other test uses (`test_ml_api.py`, not `test_api.py`)
- No network or paid model call in a test: stub the client
- A skipped test is not a pass; say what ran
