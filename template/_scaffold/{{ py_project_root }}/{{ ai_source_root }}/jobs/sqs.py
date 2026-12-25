"""SQS adapter over an injected client. Stub-tested only: no live AWS run backs it.

No AWS package is imported at module level. `make_sqs_client` is the only place
`boto3` is imported, lazily, because the dependency exists only behind
`include_job_queue`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .jobqueue import REPLAY_VISIBILITY_S, Message
from .settings import SQS_MAX_VISIBILITY_S, JobSettings, Refused


@dataclass(frozen=True)
class SqsHandle:
    receipt: str
    body: str


def _clamp(seconds: float) -> int:
    return int(min(SQS_MAX_VISIBILITY_S, max(0, math.ceil(seconds))))


class SqsQueue:
    """At-least-once queue. Standard queues have no ordering and no offsets."""

    def __init__(
        self,
        client: Any,
        queue_url: str,
        dead_letter_url: str,
        *,
        wait_s: int = 10,
    ) -> None:
        if not queue_url:
            raise Refused("JOBS_QUEUE_URL is not set")
        if not dead_letter_url:
            raise Refused("JOBS_DEAD_LETTER_URL is not set")
        self._client = client
        self._url = queue_url
        self._dlq = dead_letter_url
        self._wait_s = wait_s

    def send(self, job_id: str) -> None:
        self._client.send_message(QueueUrl=self._url, MessageBody=job_id)

    def _receive(self, url: str, visibility_s: float, wait_s: int) -> Message | None:
        resp = self._client.receive_message(
            QueueUrl=url,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=wait_s,
            VisibilityTimeout=_clamp(visibility_s),
            AttributeNames=["ApproximateReceiveCount"],
        )
        messages = resp.get("Messages") or []
        if not messages:
            return None
        raw = messages[0]
        count = int(raw.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
        return Message(raw["Body"], SqsHandle(raw["ReceiptHandle"], raw["Body"]), count)

    def receive(self, visibility_s: float) -> Message | None:
        return self._receive(self._url, visibility_s, self._wait_s)

    def ack(self, handle: SqsHandle) -> None:
        self._client.delete_message(QueueUrl=self._url, ReceiptHandle=handle.receipt)

    def release(self, handle: SqsHandle, delay_s: float) -> None:
        self._client.change_message_visibility(
            QueueUrl=self._url,
            ReceiptHandle=handle.receipt,
            VisibilityTimeout=_clamp(delay_s),
        )

    def dead_letter(self, handle: SqsHandle) -> None:
        # Send first: a crash between the two leaves a duplicate, not a loss.
        self._client.send_message(QueueUrl=self._dlq, MessageBody=handle.body)
        self._client.delete_message(QueueUrl=self._url, ReceiptHandle=handle.receipt)

    def receive_dead(self, visibility_s: float = REPLAY_VISIBILITY_S) -> Message | None:
        return self._receive(self._dlq, visibility_s, 0)

    def ack_dead(self, handle: SqsHandle) -> None:
        self._client.delete_message(QueueUrl=self._dlq, ReceiptHandle=handle.receipt)


def make_sqs_client(region: str | None = None) -> Any:
    try:
        import boto3  # lazy: the optional dependency lives behind include_job_queue
    except ImportError:
        raise Refused("boto3 not installed: enable include_job_queue") from None
    return boto3.client("sqs", region_name=region)


def require_sqs_settings(settings: JobSettings) -> None:
    """Name the missing variable, never its value."""
    for name, value in (
        ("JOBS_QUEUE_URL", settings.queue_url),
        ("JOBS_DEAD_LETTER_URL", settings.dead_letter_url),
        ("JOBS_AWS_REGION", settings.region),
    ):
        if not value:
            raise Refused(f"{name} is not set")


def make_sqs_queue(settings: JobSettings, client: Any | None = None) -> SqsQueue:
    require_sqs_settings(settings)
    client = client if client is not None else make_sqs_client(settings.region)
    return SqsQueue(client, settings.queue_url or "", settings.dead_letter_url or "")
