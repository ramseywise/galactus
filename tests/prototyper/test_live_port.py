"""Contract tests for the live port, against recorded Messages API shapes.

No network and no spend: the client is a fake that replays a recorded reply or raises a real
SDK error built offline, and sockets are blocked for the whole module. Each shape must end
in the outcome the scripted port already produces for it, with the call's cost on the meter.

Not covered here, and not verified anywhere: that the API accepts the request this port
builds. That needs one paid call (issue #60, part B).
"""

import json
import socket

import anthropic
import httpx
import pytest
from anthropic.types import Message
from pydantic import BaseModel, ValidationError

from prototyper.calls import structured_call
from prototyper.meter import Meter, cost_of
from prototyper.ports import (
    API_KEY_ENV,
    AnthropicPort,
    GuardedPort,
    LiveCallFailed,
    LivePortRefused,
    ModelOutputInvalid,
    ModelRefused,
    ModelReplyTruncated,
    ModelReplyUnusable,
    TransientModelError,
    Usage,
    has_open_object,
)
from prototyper.schemas import Design, Requirements, ReviewerFindings, TrackDecision
from prototyper.scripted import reporter_responder
from prototyper.trace import TRACE_FILE, Tracer, read_events
from tests.prototyper.conftest import finding

KEY = "sk-ant-test-0000-not-a-real-key"
ENV = {API_KEY_ENV: KEY}
MODEL = "claude-sonnet-5-5"
REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


class Answer(BaseModel):
    x: int


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def no_socket(*a, **k):
        raise AssertionError("network attempted")

    monkeypatch.setattr(socket, "socket", no_socket)


def recorded(text, *, stop_reason="end_turn", usage=None, content=None):
    """A Messages API reply as it arrives on the wire, parsed by the SDK's own type."""
    return Message.model_validate(
        {
            "id": "msg_01RecordedShape",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": content if content is not None else [{"type": "text", "text": text}],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": usage
            or {
                "input_tokens": 1200,
                "output_tokens": 300,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        }
    )


def status_error(cls, status, kind, message="recorded error"):
    return cls(
        message,
        response=httpx.Response(status, request=REQUEST),
        body={"type": "error", "error": {"type": kind, "message": message}},
    )


class FakeClient:
    """Stands in for `anthropic.Anthropic`: same `messages.create` keywords, same `close`."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.keys = []
        self.closed = 0
        self.messages = self

    def factory(self, api_key):
        self.keys.append(api_key)
        return self

    def create(self, *, model, max_tokens, system, messages, output_config=None):
        self.requests.append(
            {
                "model": model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": messages,
                "output_config": output_config,
            }
        )
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        self.closed += 1


def live(replies, ceiling=1.0):
    client = FakeClient(replies)
    meter = Meter(ceiling)
    port = GuardedPort(AnthropicPort(ENV, client_factory=client.factory), live=True, meter=meter)
    return port, client, meter


def call(port, tmp_path, schema=Answer, sleeps=None):
    with Tracer(tmp_path) as tracer:
        return structured_call(
            port,
            node="n",
            system="SYSTEM",
            user="USER",
            schema=schema,
            tracer=tracer,
            sleep=(sleeps if sleeps is not None else []).append,
        )


def model_calls(tmp_path):
    return [e for e in read_events(tmp_path / TRACE_FILE) if e["event"] == "model.call"]


# --- the five recorded shapes ---------------------------------------------------------------


def test_a_valid_reply_is_parsed_charged_and_traced(tmp_path):
    port, client, meter = live([recorded('{"x": 7}')])
    assert call(port, tmp_path) == Answer(x=7)
    assert meter.spent == pytest.approx((1200 * 2.00 + 300 * 10.00) / 1e6)
    (event,) = model_calls(tmp_path)
    assert event["outcome"] == "valid" and event["usage"]["input_tokens"] == 1200
    assert client.closed == 1


def test_a_refusal_is_charged_and_ends_as_invalid_output_with_no_second_call(tmp_path):
    usage = {"input_tokens": 900, "output_tokens": 12}
    port, client, meter = live([recorded("I can't help.", stop_reason="refusal", usage=usage)])
    with pytest.raises(ModelRefused) as exc:
        call(port, tmp_path)
    assert isinstance(exc.value, ModelOutputInvalid)  # what every node already handles
    assert len(client.requests) == 1  # a refusal is not repaired and not retried
    assert meter.spent == pytest.approx((900 * 2.00 + 12 * 10.00) / 1e6)
    (event,) = model_calls(tmp_path)
    assert event["outcome"] == "refusal" and event["output"] is None


def test_a_truncated_reply_is_charged_and_never_read_as_an_object(tmp_path):
    """Half an object must not validate. `{"x": 1` cut short would, if content were read."""
    cut = recorded(
        '{"x": 1', stop_reason="max_tokens", usage={"input_tokens": 1000, "output_tokens": 16000}
    )
    port, client, meter = live([cut])
    with pytest.raises(ModelReplyTruncated) as exc:
        call(port, tmp_path)
    assert isinstance(exc.value, ModelOutputInvalid) and exc.value.reason == "max_tokens"
    assert len(client.requests) == 1
    assert meter.spent == pytest.approx((1000 * 2.00 + 16000 * 10.00) / 1e6)
    assert model_calls(tmp_path)[0]["outcome"] == "max_tokens"


def test_a_rate_limit_is_transient_and_retried_by_the_call_layer(tmp_path):
    limited = status_error(anthropic.RateLimitError, 429, "rate_limit_error")
    port, client, meter = live([limited, recorded('{"x": 1}')])
    sleeps = []
    assert call(port, tmp_path, sleeps=sleeps) == Answer(x=1)
    assert len(client.requests) == 2 and sleeps == [1.0]
    assert client.closed == 2
    assert meter.spent == pytest.approx((1200 * 2.00 + 300 * 10.00) / 1e6)  # one billed call


def test_a_timeout_is_transient_and_gives_up_after_the_retry_budget(tmp_path):
    port, client, meter = live([anthropic.APITimeoutError(request=REQUEST) for _ in range(4)])
    sleeps = []
    with pytest.raises(TransientModelError, match="APITimeoutError"):
        call(port, tmp_path, sleeps=sleeps)
    assert len(client.requests) == 4 and sleeps == [1.0, 2.0, 4.0]
    assert meter.spent == 0.0 and model_calls(tmp_path) == []


# --- neighbours of the five -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("cls", "status", "kind"),
    [
        (anthropic.InternalServerError, 500, "api_error"),
        (anthropic.OverloadedError, 529, "overloaded_error"),
    ],
)
def test_server_side_errors_are_transient(cls, status, kind):
    port, _, _ = live([status_error(cls, status, kind)])
    with pytest.raises(TransientModelError, match=f"HTTP {status}"):
        port.complete(node="n", system="s", user="u", schema=Answer)


def test_a_connection_error_is_transient():
    port, _, _ = live([anthropic.APIConnectionError(request=REQUEST)])
    with pytest.raises(TransientModelError):
        port.complete(node="n", system="s", user="u", schema=Answer)


@pytest.mark.parametrize(
    ("cls", "status", "kind"),
    [
        (anthropic.AuthenticationError, 401, "authentication_error"),
        (anthropic.BadRequestError, 400, "invalid_request_error"),
        (anthropic.PermissionDeniedError, 403, "permission_error"),
    ],
)
def test_errors_a_retry_cannot_fix_are_not_retried(tmp_path, cls, status, kind):
    port, client, meter = live([status_error(cls, status, kind)])
    sleeps = []
    with pytest.raises(LiveCallFailed, match=f"HTTP {status}"):
        call(port, tmp_path, sleeps=sleeps)
    assert len(client.requests) == 1 and sleeps == [] and meter.spent == 0.0
    assert client.closed == 1


def test_a_reply_that_fails_the_schema_gets_the_one_repair_call_and_both_are_charged(tmp_path):
    port, client, meter = live([recorded('{"x": "seven"}'), recorded('{"x": 7}')])
    assert call(port, tmp_path) == Answer(x=7)
    assert "failed validation" in client.requests[1]["messages"][0]["content"]
    assert meter.spent == pytest.approx(2 * (1200 * 2.00 + 300 * 10.00) / 1e6)
    assert [e["outcome"] for e in model_calls(tmp_path)] == ["invalid", "valid_after_repair"]


@pytest.mark.parametrize("text", ["not json", "[1, 2]", ""])
def test_a_complete_reply_that_is_not_a_json_object_is_unusable_and_charged(text):
    port, _, meter = live([recorded(text)])
    with pytest.raises(ModelReplyUnusable) as exc:
        port.complete(node="n", system="s", user="u", schema=Answer)
    assert exc.value.reason == "not_json_object" and meter.spent > 0


def test_thinking_blocks_are_skipped_and_a_fenced_object_is_read():
    content = [
        {"type": "thinking", "thinking": "hm", "signature": "sig"},
        {"type": "text", "text": '```json\n{"x": 3}\n```'},
    ]
    port, _, _ = live([recorded("", content=content)])
    assert port.complete(node="n", system="s", user="u", schema=Answer).parsed == {"x": 3}


def test_the_ceiling_outranks_an_unusable_reply():
    from prototyper.ports import SpendCeilingExceeded

    port, _, meter = live([recorded("no", stop_reason="refusal")], ceiling=0.0001)
    with pytest.raises(SpendCeilingExceeded):
        port.complete(node="n", system="s", user="u", schema=Answer)
    assert meter.spent > 0.0001


# --- cost: code counts ----------------------------------------------------------------------


def test_cache_tokens_from_the_api_are_priced_not_dropped():
    usage = {
        "input_tokens": 100,
        "output_tokens": 50,
        "cache_creation_input_tokens": 2000,
        "cache_read_input_tokens": 30000,
    }
    port, _, meter = live([recorded('{"x": 1}', usage=usage)])
    result = port.complete(node="n", system="s", user="u", schema=Answer)
    assert result.usage == Usage(MODEL, 100, 50, 2000, 30000)
    expected = (100 * 2.00 + 50 * 10.00 + 2000 * 4.00 + 30000 * 0.10) / 1e6
    assert meter.spent == pytest.approx(expected)


def test_null_cache_counts_are_read_as_zero():
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": None}
    port, _, _ = live([recorded('{"x": 1}', usage=usage)])
    assert port.complete(node="n", system="s", user="u", schema=Answer).usage == Usage(MODEL, 10, 5)


def test_cost_rounds_up_to_a_whole_micro_dollar_and_never_down():
    assert cost_of(Usage("claude-haiku-5-5", input_tokens=1)) == pytest.approx(1e-6)  # 0.1 micro
    assert cost_of(Usage("scripted")) == 0.0


def test_a_model_with_no_price_is_refused_when_the_port_is_built():
    with pytest.raises(LivePortRefused, match="no price for model"):
        AnthropicPort(ENV, model="claude-unknown-9")


# --- the key --------------------------------------------------------------------------------


def test_the_key_goes_to_the_client_and_nowhere_else(tmp_path):
    port, client, _ = live([recorded('{"x": 1}')])
    call(port, tmp_path)
    assert client.keys == [KEY]
    assert KEY not in json.dumps(client.requests)  # not in a prompt or any request field
    assert KEY not in (tmp_path / TRACE_FILE).read_text()
    # The port keeps the environment it was given, to read at call time; never the key itself.
    assert KEY not in [v for v in vars(port.inner).values() if isinstance(v, str)]


def test_the_key_is_read_at_call_time_not_when_the_port_is_built():
    env = {}
    client = FakeClient([recorded('{"x": 1}')])
    port = AnthropicPort(env, client_factory=client.factory)  # builds with no key present
    with pytest.raises(LivePortRefused, match="ANTHROPIC_API_KEY is not set"):
        port.complete(node="n", system="s", user="u", schema=Answer)
    assert client.keys == [] and client.requests == []
    env[API_KEY_ENV] = KEY
    port.complete(node="n", system="s", user="u", schema=Answer)
    assert client.keys == [KEY]


def test_a_blank_key_is_a_missing_key():
    client = FakeClient([])
    port = AnthropicPort({API_KEY_ENV: "  "}, client_factory=client.factory)
    with pytest.raises(LivePortRefused):
        port.complete(node="n", system="s", user="u", schema=Answer)
    assert client.keys == []


def test_an_error_that_echoes_the_key_is_scrubbed_and_carries_no_sdk_error():
    echo = status_error(
        anthropic.AuthenticationError, 401, "authentication_error", f"invalid x-api-key {KEY}"
    )
    port, _, _ = live([echo])
    with pytest.raises(LiveCallFailed) as exc:
        port.complete(node="n", system="s", user="u", schema=Answer)
    assert KEY not in str(exc.value) and "[redacted]" in str(exc.value)
    # The SDK error holds the request and its headers; it must not ride along.
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


def test_the_default_client_is_built_without_sdk_retries_and_with_a_timeout():
    from prototyper import ports

    client = ports._default_client(KEY)  # constructing a client opens no connection
    try:
        assert client.max_retries == 0  # calls._complete owns the retry budget
        assert client.timeout == ports.REQUEST_TIMEOUT_S
    finally:
        client.close()


# --- the request ----------------------------------------------------------------------------


def test_the_request_carries_the_priced_model_the_prompt_and_a_closed_schema():
    port, client, _ = live([recorded('{"x": 1}')])
    port.complete(node="n", system="SYSTEM", user="USER", schema=Answer)
    (request,) = client.requests
    assert request["model"] == MODEL and request["max_tokens"] == 16_000
    assert request["system"] == "SYSTEM"
    assert request["messages"] == [{"role": "user", "content": "USER"}]
    fmt = request["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["additionalProperties"] is False
    assert fmt["schema"]["required"] == ["x"]


@pytest.mark.parametrize("schema", [TrackDecision, Requirements, Design, ReviewerFindings])
def test_closed_node_schemas_are_sent_as_structured_output(schema):
    port, client, _ = live([recorded("{}")])
    port.complete(node="n", system="s", user="u", schema=schema)
    sent = client.requests[0]["output_config"]["format"]["schema"]
    assert not has_open_object(sent)
    assert set(sent["required"]) == set(schema.model_fields)


def test_findings_are_sent_as_structured_output_with_every_finding_field_closed(tmp_path):
    """#66: an untyped `dict` item gave the API nothing to enforce, so this one schema went
    out unconstrained. Typed, it is the same kind of request as `Design`."""
    item = finding("intent", prefix="IN")
    port, client, _ = live([recorded(json.dumps({"findings": [item]}))])
    reply = call(port, tmp_path, schema=ReviewerFindings)
    sent = client.requests[0]["output_config"]["format"]["schema"]
    shape = sent["$defs"]["FindingShape"]
    assert sent["properties"]["findings"]["items"] == {"$ref": "#/$defs/FindingShape"}
    assert shape["additionalProperties"] is False
    assert {"id", "reporter", "location", "claim", "severity", "quoted_span"} <= set(
        shape["required"]
    )
    assert [f.model_dump(mode="json", exclude_unset=True) for f in reply.findings] == [item]


def test_an_open_schema_is_still_sent_unconstrained():
    class Open(BaseModel):
        items: list[dict]

    port, client, _ = live([recorded("{}")])
    port.complete(node="n", system="s", user="u", schema=Open)
    assert client.requests[0]["output_config"] is None


def test_a_malformed_finding_is_a_schema_failure_but_a_wrong_prefix_is_not():
    """The shape goes to the API; the cross-field rules stay with the review node."""
    with pytest.raises(ValidationError):
        ReviewerFindings.model_validate({"findings": [{"id": "IN-001", "quoted_span": "x"}]})
    wrong_prefix = finding("intent", prefix="AR")
    assert ReviewerFindings.model_validate({"findings": [wrong_prefix]}).findings
    assert ReviewerFindings.model_validate(reporter_responder("", "")).findings == []


# --- the SDK floor (#60 step 1) -------------------------------------------------------------


def _version_tuple(text):
    return tuple(int(p) for p in text.split(".")[:2])


def test_sdk_floor_is_2_23_in_the_pin_and_in_the_environment():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    deps = tomllib.loads((root / "pyproject.toml").read_text())["project"]["dependencies"]
    (pin,) = [d for d in deps if d.replace(" ", "").startswith("anthropic")]
    lower = pin.replace(" ", "").split(">=")[1].split(",")[0]
    assert _version_tuple(lower) >= (2, 23), pin
    assert _version_tuple(anthropic.__version__) >= (2, 23), anthropic.__version__


# --- the five shapes on real SDK types (#60 step 2) -----------------------------------------

FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


def _fixture_message(name):
    body = json.loads((FIXTURES / f"{name}.json").read_text())
    body.pop("_note")  # the fixture header says these are hand-written, not captured
    return Message.model_validate(body)


def _timeout():
    return anthropic.APITimeoutError(request=REQUEST)


@pytest.mark.parametrize(
    ("reply", "outcome", "charged"),
    [
        (lambda: _fixture_message("message_valid"), "ModelResult", True),
        (lambda: _fixture_message("message_refusal"), "ModelRefused", True),
        (lambda: _fixture_message("message_truncated"), "ModelReplyTruncated", True),
        (
            lambda: status_error(anthropic.RateLimitError, 429, "rate_limit_error"),
            "Transient",
            False,
        ),
        (_timeout, "Transient", False),
    ],
    ids=["valid", "refusal", "truncated", "rate_limit", "timeout"],
)
def test_real_sdk_shapes_map_to_the_scripted_outcomes(reply, outcome, charged):
    port, _, meter = live([reply()])
    expected = {
        "ModelResult": None,
        "ModelRefused": ModelRefused,
        "ModelReplyTruncated": ModelReplyTruncated,
        "Transient": TransientModelError,
    }[outcome]
    if expected is None:
        assert port.complete(node="n", system="s", user="u", schema=Answer).parsed == {"x": 7}
    else:
        with pytest.raises(expected):
            port.complete(node="n", system="s", user="u", schema=Answer)
    assert (meter.spent > 0) is charged


def test_real_sdk_malformed_usage_is_typed():
    """A billed reply whose usage cannot be read must not escape as an AttributeError, and
    must say the call may have been billed and not recorded."""
    from types import SimpleNamespace

    reply = SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text='{"x": 1}')],
        usage=SimpleNamespace(output_tokens=50),  # no input_tokens
    )
    port, _, _ = live([reply])
    with pytest.raises(ModelReplyUnusable, match="may have been billed"):
        port.complete(node="n", system="s", user="u", schema=Answer)


def test_real_sdk_other_api_errors_are_typed_and_not_retried():
    """An APIError that is neither a status nor a connection error arrives after a response
    existed, so it may have been billed. Typed, scrubbed, and never retried."""
    err = anthropic.APIResponseValidationError(
        response=httpx.Response(200, request=REQUEST), body=None, message=f"bad {KEY}"
    )
    port, client, _ = live([err])
    with pytest.raises(LiveCallFailed, match="may have been billed") as exc:
        port.complete(node="n", system="s", user="u", schema=Answer)
    assert KEY not in str(exc.value) and len(client.requests) == 1
