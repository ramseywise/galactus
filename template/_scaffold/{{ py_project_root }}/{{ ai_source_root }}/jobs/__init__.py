"""Generic job queue, at-least-once worker, dead-letter replay and enqueue/status router.

Optional capability (`include_job_queue`). Nothing here is mounted by default; see
README.md for the wiring, the SQS semantics and the stated limits. Tested with a
stub SQS client only: no live AWS run backs any claim in this package.

Submodules are imported by name (`jobs.worker`, `jobs.api`, ...) so that importing
the package never pulls in FastAPI or boto3.
"""
