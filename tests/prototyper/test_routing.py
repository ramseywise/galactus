"""Provider routing and the OpenAI and Google live ports, against recorded reply shapes.

No network and no spend: every request goes to an `httpx.MockTransport`, and sockets are
blocked for the whole module. The reply bodies are hand-written from the vendors' API
references (read 2027-01-02), not captured from a live call.

Not covered here, and only verified by a paid call: that each API accepts the request its
port builds.
"""

import json
import socket

import httpx
import pytest
from pydantic import BaseModel

from prototyper import cli as cli_mod
from prototyper.http_ports import GooglePort, OpenAIPort, strict_schema
from prototyper.meter import Meter
from prototyper.ports import (
    AnthropicPort,
    GuardedPort,
    LiveCallFailed,
    LivePortRefused,
    ModelOutputInvalid,
    ModelRefused,
    ModelReplyTruncated,
    ModelReplyUnusable,
    ModelResult,
    TransientModelError,
    Usage,
    has_open_object,
)
from prototyper.prices import PROVIDER_BY_MODEL, SOURCES, cost_micro_usd
from prototyper.routing import (
    NODES,
    PROVIDERS,
    RoutedPort,
    Routing,
    RoutingError,
    live_port,
    resolve,
)
from prototyper.schemas import Design, Requirements, ReviewerFindings, TrackDecision
from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.graph_helpers import run_cli, write_prd

OPENAI_KEY = "sk-openai-test-0000-not-a-real-key"
GOOGLE_KEY = "AIza-test-0000-not-a-real-key"
GPT, GEMINI = "gpt-6.2-sol", "gemini-4-hydrogen"
ENV = {"OPENAI_API_KEY": OPENAI_KEY, "GOOGLE_API_KEY": GOOGLE_KEY}


class Answer(BaseModel):
    x: int
    note: str = ""


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def no_socket(*a, **k):
        raise AssertionError("network attempted")

    monkeypatch.setattr(socket, "socket", no_socket)


class Wire:
    """Replays recorded replies and keeps every request that reached the transport."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    def factory(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    def body(self, index=0):
        return json.loads(self.requests[index].content)


def openai_reply(text='{"x": 7, "note": ""}', *, finish="stop", refusal=None, usage=None):
    return 200, {
        "id": "chatcmpl-recorded",
        "object": "chat.completion",
        "model": GPT,
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {"role": "assistant", "content": text, "refusal": refusal},
            }
        ],
        "usage": usage
        if usage is not None
        else {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500},
    }


def google_reply(text='{"x": 7, "note": ""}', *, finish="STOP", usage=None, parts=None):
    return 200, {
        "candidates": [
            {
                "content": {"role": "model", "parts": parts or [{"text": text}]},
                "finishReason": finish,
            }
        ],
        "usageMetadata": usage
        if usage is not None
        else {"promptTokenCount": 1200, "candidatesTokenCount": 300, "totalTokenCount": 1500},
    }


def openai(replies, ceiling=1.0):
    wire, meter = Wire(replies), Meter(ceiling)
    port = OpenAIPort(ENV, model=GPT, client_factory=wire.factory)
    return GuardedPort(port, live=True, meter=meter), wire, meter


def google(replies, ceiling=1.0):
    wire, meter = Wire(replies), Meter(ceiling)
    port = GooglePort(ENV, model=GEMINI, client_factory=wire.factory)
    return GuardedPort(port, live=True, meter=meter), wire, meter


def ask(port, schema=Answer):
    return port.complete(node="n", system="SYSTEM", user="USER", schema=schema)


# --- the price rows --------------------------------------------------------------------------

# 1M input, 100K output, 10M cache read; no cache write (neither vendor bills one here).
USAGE = {
    "input_tokens": 1_000_000,
    "output_tokens": 100_000,
    "cache_creation_tokens": 0,
    "cache_read_tokens": 10_000_000,
}
EXPECTED_MICRO_USD = {
    "gpt-6.2-sol": 4_000_000,  # 2 + 1 + 1
    "gpt-6.1-terra": 2_000_000,  # 1 + 0.5 + 0.5
    "gpt-6-luna": 250_000,  # 0.10 + 0.05 + 0.10
    "gemini-4-neon": 6_000_000,  # 3 + 1.5 + 1.5
    "gemini-4-hydrogen": 3_000_000,  # 1.5 + 0.75 + 0.75
}


@pytest.mark.parametrize("model", sorted(EXPECTED_MICRO_USD))
def test_cost_of_a_fixed_usage_on_the_non_anthropic_rows(model):
    assert cost_micro_usd(model, USAGE) == EXPECTED_MICRO_USD[model]


def test_every_non_anthropic_row_has_a_figure_a_provider_with_a_port_and_a_source():
    others = {m for m, p in PROVIDER_BY_MODEL.items() if p != "anthropic"}
    assert others == set(EXPECTED_MICRO_USD)
    assert set(PROVIDER_BY_MODEL.values()) <= set(PROVIDERS)
    for provider in PROVIDERS:
        assert SOURCES[provider]["url"].startswith("https://") and SOURCES[provider]["read"]


def test_a_cache_write_on_a_row_with_no_write_rate_is_refused_not_priced_at_zero():
    from prototyper.prices import CacheRateMissing

    with pytest.raises(CacheRateMissing):
        cost_micro_usd(GPT, {**USAGE, "cache_creation_tokens": 1})


# --- OpenAI: the recorded shapes -------------------------------------------------------------


def test_openai_valid_reply_is_parsed_and_charged_at_its_own_rates():
    port, _wire, meter = openai([openai_reply()])
    result = ask(port)
    assert isinstance(result, ModelResult) and result.parsed == {"x": 7, "note": ""}
    assert result.usage == Usage(GPT, 1200, 300)
    assert meter.spent == pytest.approx((1200 * 2.00 + 300 * 10.00) / 1e6)


def test_openai_cached_prompt_tokens_are_split_out_and_priced_at_the_read_rate():
    usage = {
        "prompt_tokens": 10_000,
        "completion_tokens": 50,
        "prompt_tokens_details": {"cached_tokens": 8_000},
        "completion_tokens_details": {"reasoning_tokens": 40},
    }
    port, _, meter = openai([openai_reply(usage=usage)])
    assert ask(port).usage == Usage(GPT, 2_000, 50, 0, 8_000)
    assert meter.spent == pytest.approx((2_000 * 2.00 + 50 * 10.00 + 8_000 * 0.10) / 1e6)


def test_openai_refusal_is_charged_and_is_invalid_output():
    usage = {"prompt_tokens": 900, "completion_tokens": 12}
    port, wire, meter = openai([openai_reply(None, refusal="I can't help.", usage=usage)])
    with pytest.raises(ModelRefused) as exc:
        ask(port)
    assert isinstance(exc.value, ModelOutputInvalid) and len(wire.requests) == 1
    assert meter.spent == pytest.approx((900 * 2.00 + 12 * 10.00) / 1e6)


def test_openai_content_filter_is_a_refusal():
    port, _, meter = openai([openai_reply("", finish="content_filter")])
    with pytest.raises(ModelRefused):
        ask(port)
    assert meter.spent > 0


def test_openai_truncated_reply_is_charged_and_never_read_as_an_object():
    port, _, meter = openai([openai_reply('{"x": 1', finish="length")])
    with pytest.raises(ModelReplyTruncated) as exc:
        ask(port)
    assert exc.value.reason == "max_tokens" and meter.spent > 0


@pytest.mark.parametrize("status", [408, 409, 429, 500, 503])
def test_openai_statuses_a_retry_can_clear_are_transient_and_not_charged(status):
    port, _, meter = openai([(status, {"error": {"message": "slow down"}})])
    with pytest.raises(TransientModelError, match=f"HTTP {status}"):
        ask(port)
    assert meter.spent == 0.0


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_openai_statuses_a_retry_cannot_fix_fail_once_and_are_not_charged(status):
    port, wire, meter = openai([(status, {"error": {"message": "no"}})])
    with pytest.raises(LiveCallFailed, match=f"HTTP {status}"):
        ask(port)
    assert len(wire.requests) == 1 and meter.spent == 0.0


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout("t"), httpx.ConnectError("c"), httpx.RemoteProtocolError("p")]
)
def test_transport_failures_are_transient(error):
    port, _, meter = openai([error])
    with pytest.raises(TransientModelError):
        ask(port)
    assert meter.spent == 0.0


def test_openai_malformed_usage_is_typed_and_says_it_may_have_been_billed():
    port, _, _ = openai([openai_reply(usage={"completion_tokens": 50})])
    with pytest.raises(ModelReplyUnusable, match="may have been billed") as exc:
        ask(port)
    assert exc.value.reason == "usage_malformed"


def test_a_200_that_is_not_json_fails_as_possibly_billed_and_is_not_retried():
    port, wire, _ = openai([(200, "<html>gateway</html>")])
    with pytest.raises(LiveCallFailed, match="may have been billed"):
        ask(port)
    assert len(wire.requests) == 1


@pytest.mark.parametrize("text", ["not json", "[1, 2]", ""])
def test_openai_complete_reply_that_is_not_a_json_object_is_unusable_and_charged(text):
    port, _, meter = openai([openai_reply(text)])
    with pytest.raises(ModelReplyUnusable) as exc:
        ask(port)
    assert exc.value.reason == "not_json_object" and meter.spent > 0


def test_a_prompt_above_the_long_context_line_is_charged_and_stopped():
    """Above 272K prompt tokens the vendor bills a higher rate the table does not hold."""
    usage = {"prompt_tokens": 272_001, "completion_tokens": 10}
    port, _, meter = openai([openai_reply(usage=usage)], ceiling=5.0)
    with pytest.raises(ModelReplyUnusable) as exc:
        ask(port)
    assert exc.value.reason == "long_context_rate" and meter.spent > 0
    at_the_line = {"prompt_tokens": 272_000, "completion_tokens": 10}
    port, _, _ = openai([openai_reply(usage=at_the_line)], ceiling=5.0)
    assert ask(port).parsed["x"] == 7


# --- OpenAI: the request and the key ---------------------------------------------------------


def test_openai_request_carries_the_model_the_prompt_and_a_strict_schema():
    port, wire, _ = openai([openai_reply()])
    ask(port)
    (request,) = wire.requests
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    body = wire.body()
    assert body["model"] == GPT and body["max_completion_tokens"] == 16_000
    assert body["messages"] == [
        {"role": "developer", "content": "SYSTEM"},
        {"role": "user", "content": "USER"},
    ]
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    sent = fmt["json_schema"]["schema"]
    assert sent["additionalProperties"] is False
    assert sent["required"] == ["x", "note"]  # a defaulted field is required in strict mode
    assert "default" not in json.dumps(sent) and "title" not in sent


@pytest.mark.parametrize("schema", [TrackDecision, Requirements, Design, ReviewerFindings])
def test_every_node_schema_is_closed_and_fully_required_for_strict_mode(schema):
    def objects(node):
        if isinstance(node, dict):
            if "properties" in node:
                yield node
            for value in node.values():
                yield from objects(value)
        elif isinstance(node, list):
            for value in node:
                yield from objects(value)

    sent = strict_schema(schema)
    found = list(objects(sent))
    assert found and not has_open_object(sent)
    for obj in found:
        assert obj["additionalProperties"] is False
        assert obj["required"] == list(obj["properties"])
    assert set(sent["properties"]) == set(schema.model_fields)  # field names survive the walk


def test_an_open_schema_goes_out_unconstrained_on_both_ports():
    class Open(BaseModel):
        items: list[dict]

    port, wire, _ = openai([openai_reply("{}")])
    ask(port, Open)
    assert "response_format" not in wire.body()
    port, wire, _ = google([google_reply("{}")])
    ask(port, Open)
    assert "responseJsonSchema" not in wire.body()["generationConfig"]


@pytest.mark.parametrize(
    ("make", "key", "header"),
    [(openai, OPENAI_KEY, "authorization"), (google, GOOGLE_KEY, "x-goog-api-key")],
)
def test_the_key_is_in_one_header_and_nowhere_else(make, key, header):
    reply = openai_reply() if make is openai else google_reply()
    port, wire, _ = make([reply])
    ask(port)
    (request,) = wire.requests
    assert key in request.headers[header]
    assert key not in str(request.url) and key not in request.content.decode()
    assert key not in [v for v in vars(port.inner).values() if isinstance(v, str)]


def test_the_key_is_read_at_call_time_and_a_blank_one_is_missing():
    env = {"OPENAI_API_KEY": "  "}
    wire = Wire([openai_reply()])
    port = OpenAIPort(env, model=GPT, client_factory=wire.factory)
    with pytest.raises(LivePortRefused, match="OPENAI_API_KEY is not set"):
        ask(port)
    assert wire.requests == []
    env["OPENAI_API_KEY"] = OPENAI_KEY
    assert ask(port).parsed["x"] == 7


@pytest.mark.parametrize(("make", "key"), [(openai, OPENAI_KEY), (google, GOOGLE_KEY)])
def test_an_error_that_echoes_the_key_is_scrubbed_and_carries_no_cause(make, key):
    port, _, _ = make([(401, {"error": {"message": f"Incorrect API key provided: {key}"}})])
    with pytest.raises(LiveCallFailed) as exc:
        ask(port)
    assert key not in str(exc.value) and "[redacted]" in str(exc.value)
    assert exc.value.__cause__ is None


def test_the_default_client_has_a_timeout():
    from prototyper import http_ports, ports

    client = http_ports._default_client()  # constructing a client opens no connection
    try:
        assert client.timeout == httpx.Timeout(ports.REQUEST_TIMEOUT_S)
    finally:
        client.close()


# --- Google: the recorded shapes -------------------------------------------------------------


def test_google_valid_reply_counts_thinking_as_output_and_splits_cached_input():
    usage = {
        "promptTokenCount": 10_000,
        "cachedContentTokenCount": 4_000,
        "candidatesTokenCount": 100,
        "thoughtsTokenCount": 900,
        "totalTokenCount": 11_000,
    }
    parts = [{"text": "thinking...", "thought": True}, {"text": '{"x": 3, "note": "n"}'}]
    port, _wire, meter = google([google_reply(usage=usage, parts=parts)])
    result = ask(port)
    assert result.parsed == {"x": 3, "note": "n"}  # the thought part is not the answer
    assert result.usage == Usage(GEMINI, 6_000, 1_000, 0, 4_000)
    assert meter.spent == pytest.approx((6_000 * 1.50 + 1_000 * 7.50 + 4_000 * 0.075) / 1e6)


def test_google_request_carries_the_model_the_prompt_and_the_schema():
    port, wire, _ = google([google_reply()])
    ask(port)
    (request,) = wire.requests
    assert str(request.url).endswith(f"/v1beta/models/{GEMINI}:generateContent")
    body = wire.body()
    assert body["systemInstruction"] == {"parts": [{"text": "SYSTEM"}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "USER"}]}]
    config = body["generationConfig"]
    assert config["maxOutputTokens"] == 16_000
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"]["required"] == ["x"]


@pytest.mark.parametrize("finish", ["SAFETY", "RECITATION", "PROHIBITED_CONTENT"])
def test_google_safety_stops_are_refusals_and_charged(finish):
    port, _, meter = google([google_reply("", finish=finish)])
    with pytest.raises(ModelRefused):
        ask(port)
    assert meter.spent > 0


def test_google_max_tokens_is_truncated_even_when_all_output_was_thinking():
    usage = {"promptTokenCount": 1000, "thoughtsTokenCount": 16_000}
    port, _, meter = google([google_reply('{"x": 1', finish="MAX_TOKENS", usage=usage)])
    with pytest.raises(ModelReplyTruncated) as exc:
        ask(port)
    assert exc.value.reason == "max_tokens"
    assert meter.spent == pytest.approx((1000 * 1.50 + 16_000 * 7.50) / 1e6)


def test_google_blocked_prompt_with_usage_is_a_charged_refusal():
    blocked = (
        200,
        {
            "promptFeedback": {"blockReason": "SAFETY"},
            "usageMetadata": {"promptTokenCount": 500, "totalTokenCount": 500},
        },
    )
    port, _, meter = google([blocked])
    with pytest.raises(ModelRefused):
        ask(port)
    assert meter.spent == pytest.approx(500 * 1.50 / 1e6)


def test_google_blocked_prompt_with_no_usage_fails_and_is_not_priced_at_zero():
    port, _, meter = google([(200, {"promptFeedback": {"blockReason": "SAFETY"}})])
    with pytest.raises(LiveCallFailed, match="no candidates"):
        ask(port)
    assert meter.spent == 0.0


def test_google_missing_prompt_count_is_malformed_usage():
    port, _, _ = google([google_reply(usage={"candidatesTokenCount": 5})])
    with pytest.raises(ModelReplyUnusable) as exc:
        ask(port)
    assert exc.value.reason == "usage_malformed"


@pytest.mark.parametrize(("status", "error"), [(429, TransientModelError), (400, LiveCallFailed)])
def test_google_status_errors_map_like_the_other_ports(status, error):
    port, _, meter = google([(status, {"error": {"message": "m", "status": "X"}})])
    with pytest.raises(error, match=f"HTTP {status}"):
        ask(port)
    assert meter.spent == 0.0


# --- routing ---------------------------------------------------------------------------------


def test_defaults_route_every_node_to_the_default_model_on_anthropic():
    routing = resolve({})
    assert routing == Routing() and routing.models() == ["claude-sonnet-5-5"]
    port = live_port({}, routing)
    assert isinstance(port, AnthropicPort) and port.key_env == "ANTHROPIC_API_KEY"


@pytest.mark.parametrize(
    ("model", "cls", "key_env"),
    [
        ("claude-haiku-5-5", AnthropicPort, "ANTHROPIC_API_KEY"),
        (GPT, OpenAIPort, "OPENAI_API_KEY"),
        (GEMINI, GooglePort, "GOOGLE_API_KEY"),
    ],
)
def test_a_model_picks_its_provider_port_and_key_variable(model, cls, key_env):
    port = live_port({}, resolve({}, model=model))
    assert isinstance(port, cls) and port.model == model and port.key_env == key_env


def test_the_flag_outranks_the_environment_and_routes_merge_per_node():
    env = {
        "PROTOTYPER_MODEL": GEMINI,
        "PROTOTYPER_ROUTES": f"review_design={GEMINI},draft_design={GEMINI}",
    }
    assert resolve(env).model == GEMINI
    routing = resolve(env, model=GPT, routes=["review_design=claude-haiku-5-5"])
    assert routing.model == GPT
    assert routing.routes == {"review_design": "claude-haiku-5-5", "draft_design": GEMINI}


def test_a_key_variable_can_be_renamed_per_provider_and_only_the_name_is_kept():
    env = {"OPENAI_API_KEY": "sk-default", "OPENAI_KEY_PROTO": OPENAI_KEY}
    routing = resolve(env, model=GPT, key_envs=["openai=OPENAI_KEY_PROTO"])
    wire = Wire([openai_reply()])
    port = PROVIDERS["openai"].port(
        env, model=GPT, key_env=routing.key_env("openai"), client_factory=wire.factory
    )
    ask(port)
    assert wire.requests[0].headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert OPENAI_KEY not in repr(routing)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"model": "gpt-unknown-9"}, "no price for model"),
        ({"routes": ["review=claude-haiku-5-5"]}, "unknown node"),
        ({"routes": ["review_design=gpt-unknown-9"]}, "no price for model"),
        ({"routes": ["review_design"]}, "NAME=VALUE"),
        ({"key_envs": ["azure=AZURE_KEY"]}, "unknown provider"),
        ({"key_envs": ["openai=sk-pasted-a-real-key"]}, "variable NAME"),
    ],
)
def test_what_cannot_be_routed_is_refused(kwargs, message):
    with pytest.raises(RoutingError, match=message) as exc:
        resolve({}, **kwargs)
    assert "sk-pasted-a-real-key" not in str(exc.value)


def test_a_port_refuses_a_model_that_belongs_to_another_provider():
    with pytest.raises(LivePortRefused, match="belongs to provider 'openai'"):
        AnthropicPort({}, model=GPT)
    with pytest.raises(LivePortRefused, match="belongs to provider 'anthropic'"):
        OpenAIPort({}, model="claude-sonnet-5-5")


class Recorder:
    is_paid = True

    def __init__(self, model):
        self.name, self.model, self.nodes = model, model, []

    def complete(self, *, node, system, user, schema):
        self.nodes.append(node)
        return ModelResult(parsed={"x": 1}, usage=Usage(self.model, 1000, 100), raw="")


def test_a_routed_node_goes_to_its_port_and_is_priced_on_the_model_that_answered():
    default, cheap = Recorder(GPT), Recorder("gpt-6-luna")
    meter = Meter(1.0)
    port = GuardedPort(RoutedPort(default, {"review_design": cheap}), live=True, meter=meter)
    for node in NODES:
        port.complete(node=node, system="s", user="u", schema=Answer)
    assert cheap.nodes == ["review_design"]
    assert default.nodes == [n for n in NODES if n != "review_design"]
    expected = 3 * (1000 * 2.00 + 100 * 10.00) + (1000 * 0.10 + 100 * 0.50)
    assert meter.spent == pytest.approx(expected / 1e6)


def test_routes_share_one_port_per_model():
    routing = resolve({}, model=GPT, routes=[f"review_design={GEMINI}", f"draft_design={GEMINI}"])
    port = live_port({}, routing)
    assert isinstance(port, RoutedPort) and isinstance(port.default, OpenAIPort)
    assert port.by_node["review_design"] is port.by_node["draft_design"]


def test_a_routed_port_is_still_blocked_without_the_live_flag():
    from prototyper.ports import LiveCallBlocked

    port = GuardedPort(live_port({}, resolve({}, model=GPT)), live=False, meter=Meter(1.0))
    with pytest.raises(LiveCallBlocked):
        ask(port)


# --- the CLI ---------------------------------------------------------------------------------


@pytest.fixture
def prd(tmp_path):
    return write_prd(tmp_path, PRD_AGENT)


def _dry(prd, run_dir, fake, *extra, env=None):
    argv = ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", "route-run"]
    return run_cli([*argv, *extra], {**fake.env("ok"), **(env or {})})


def test_the_estimate_names_the_routed_model_and_its_price_date(tmp_path, prd, fake_copier):
    res = _dry(prd, tmp_path / "run", fake_copier, "--model", GPT)
    assert res.code == 10, res.err
    assert f"on {GPT} " in res.err and SOURCES["openai"]["read"] in res.err


def test_the_gate_prices_what_is_left_on_the_routed_model(tmp_path, prd, fake_copier):
    """Break-it: drop ``estimate_models`` from the node context and the gate says sonnet."""
    res = _dry(prd, tmp_path / "run", fake_copier, "--model", "gpt-6-luna")
    assert res.code == 10, res.err
    cost = json.loads(res.out)["estimated_remaining_cost"]
    assert cost["model"] == "gpt-6-luna"
    assert cost["nominal_remaining_usd"] < 0.05  # sonnet's figure is 0.29


def test_the_gate_with_routes_names_every_model_and_prices_on_the_dearest(
    tmp_path, prd, fake_copier
):
    res = _dry(
        prd,
        tmp_path / "run",
        fake_copier,
        "--model",
        "gpt-6-luna",
        "--route",
        f"draft_design={GPT}",
    )
    cost = json.loads(res.out)["estimated_remaining_cost"]
    assert set(cost["model"].split(", ")) == {"gpt-6-luna", GPT}
    assert cost["nominal_remaining_usd"] == pytest.approx(0.29)


def test_the_estimate_with_routes_is_priced_on_the_dearest_model(tmp_path, prd, fake_copier):
    res = _dry(
        prd,
        tmp_path / "run",
        fake_copier,
        "--model",
        "gpt-6-luna",
        "--route",
        "draft_design=gemini-4-neon",
    )
    assert res.code == 10, res.err
    assert "priced on the dearest" in res.err
    # 70K in, 15K out on gemini-4-neon: 0.21 + 0.225
    assert "nominal 0.43 USD" in res.err


def test_the_model_can_come_from_the_environment(tmp_path, prd, fake_copier):
    res = _dry(prd, tmp_path / "run", fake_copier, env={"PROTOTYPER_MODEL": GEMINI})
    assert res.code == 10 and f"on {GEMINI} " in res.err


def test_an_unroutable_flag_exits_1_and_creates_nothing(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "never"
    res = _dry(prd, run_dir, fake_copier, "--model", "gpt-unknown-9")
    assert res.code == 1 and "no price for model" in res.err and "nothing was changed" in res.err
    assert not run_dir.exists()


def test_a_live_run_on_another_provider_asks_for_that_providers_key(tmp_path, prd, capsys):
    code = cli_mod.main(
        ["run", str(prd), "--run-dir", str(tmp_path / "live"), "--model", GPT],
        env={"PROTOTYPER_LIVE": "1", "ANTHROPIC_API_KEY": "sk-ant-present"},
    )
    err = capsys.readouterr().err
    assert code == 1 and "OPENAI_API_KEY is not set; no live call was made" in err
