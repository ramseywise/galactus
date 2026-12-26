---
paths: ["tests/**"]
---
# Tests

- Every new check carries a break-it case: remove the guarded thing and watch it fail
- No network or paid model call in a test: stub the client
- Test files collected in one pytest session need unique basenames
- A skipped test is not a pass; say what ran
