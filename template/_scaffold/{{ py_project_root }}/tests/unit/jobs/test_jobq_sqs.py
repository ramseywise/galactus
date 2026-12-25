import subprocess
import sys

import pytest

from jobs.jobqueue import Message
from jobs.settings import JobSettings, Refused
from jobs.sqs import SqsQueue, make_sqs_client, make_sqs_queue


class StubSqs:
    def __init__(self):
        self.calls = []
        self.inbox = []

    def send_message(self, **kw):
        self.calls.append(("send", kw))

    def receive_message(self, **kw):
        self.calls.append(("receive", kw))
        return {"Messages": [self.inbox.pop(0)] if self.inbox else []}

    def delete_message(self, **kw):
        self.calls.append(("delete", kw))

    def change_message_visibility(self, **kw):
        self.calls.append(("change", kw))


def msg(body="j1", rc="1"):
    return {"Body": body, "ReceiptHandle": "r1", "Attributes": {"ApproximateReceiveCount": rc}}


def test_send_receive_ack_roundtrip():
    c = StubSqs()
    q = SqsQueue(c, "main", "dlq")
    q.send("j1")
    c.inbox.append(msg())
    m = q.receive(30)
    assert isinstance(m, Message) and m.job_id == "j1"
    q.ack(m.handle)
    assert [k for k, _ in c.calls] == ["send", "receive", "delete"]
    assert c.calls[0][1] == {"QueueUrl": "main", "MessageBody": "j1"}


def test_visibility_rounds_up():
    c = StubSqs()
    SqsQueue(c, "main", "dlq").receive(30.2)
    assert c.calls[0][1]["VisibilityTimeout"] == 31


def test_receive_count_read_from_attribute():
    c = StubSqs()
    c.inbox.append(msg(rc="4"))
    assert SqsQueue(c, "main", "dlq").receive(5).receive_count == 4


def test_release_calls_change_visibility_clamped():
    c = StubSqs()
    q = SqsQueue(c, "main", "dlq")
    c.inbox.append(msg())
    m = q.receive(5)
    q.release(m.handle, 10**6)
    kind, kw = c.calls[-1]
    assert kind == "change" and kw["VisibilityTimeout"] == 43200


def test_dead_letter_sends_before_delete():
    c = StubSqs()
    q = SqsQueue(c, "main", "dlq")
    c.inbox.append(msg())
    m = q.receive(5)
    q.dead_letter(m.handle)
    assert [k for k, _ in c.calls[-2:]] == ["send", "delete"]
    assert c.calls[-2][1]["QueueUrl"] == "dlq"


def test_missing_dlq_url_refused_at_construction():
    with pytest.raises(Refused):
        SqsQueue(StubSqs(), "main", "")


def test_unset_queue_url_refused_naming_variable_only():
    with pytest.raises(Refused) as e:
        make_sqs_queue(JobSettings(queue_backend="sqs"), client=StubSqs())
    assert "JOBS_QUEUE_URL" in str(e.value)


def test_module_import_does_not_import_boto3():
    code = (
        "import sys, importlib.util, pathlib;"
        f"p = pathlib.Path({__import__('jobs').__file__!r}).parent;"
        "s = importlib.util.spec_from_file_location('jobs', p/'__init__.py', submodule_search_locations=[str(p)]);"
        "m = importlib.util.module_from_spec(s); sys.modules['jobs'] = m; s.loader.exec_module(m);"
        "import jobs.sqs;"
        "assert 'boto3' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_make_client_without_boto3_refuses_naming_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)
    with pytest.raises(Refused, match="include_job_queue"):
        make_sqs_client()
