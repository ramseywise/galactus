"""The live adapter and the model adapter, against fakes. Nothing here opens a socket."""

from __future__ import annotations

import socket

import pytest

from core.research.live import LiveConfigError, LiveSearch, httpx_transport
from core.research.model_adapter import GatewayModel
from core.research.ports import FetchFailed, SearchFailed, SearchSchemaError
from core.research.settings import load_settings

KEY = "sk-secret-123"
HOST = "api.example-search.test"
ENDPOINT = f"https://{HOST}/search"
GOOD = {"results": [{"title": "T", "url": "https://other.example/page", "content": "snippet text"}]}


class Transport:
    def __init__(self, response=None, exc=None):
        self.response, self.exc, self.calls = response if response is not None else GOOD, exc, []

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        if self.exc:
            raise self.exc
        return self.response


def make(**kw):
    args = {
        "enabled": True,
        "api_key": KEY,
        "search_host": HOST,
        "usd_per_call": 0.01,
        "transport": Transport(),
        "endpoint": ENDPOINT,
    }
    args.update(kw)
    return LiveSearch(**args)


def test_live_disabled_refuses_even_with_key_and_hosts():
    with pytest.raises(LiveConfigError):
        make(enabled=False)


def test_settings_flag_defaults_false_and_is_not_inferred_from_key():
    s = load_settings(
        {
            "RESEARCH_SEARCH_API_KEY": KEY,
            "RESEARCH_SEARCH_HOST": HOST,
            "RESEARCH_SEARCH_USD_PER_CALL": "0.01",
        }
    )
    assert s.live_search_enabled is False and s.use_model_planning is False
    assert load_settings({}).live_search_enabled is False


def test_settings_flag_true_only_for_exact_true_string():
    for raw in ("True", "1", "yes", "TRUE", " true", "true "):
        assert (
            load_settings(
                {"RESEARCH_LIVE_SEARCH": raw, "RESEARCH_USE_MODEL_PLANNING": raw}
            ).live_search_enabled
            is False
        )
    s = load_settings({"RESEARCH_LIVE_SEARCH": "true", "RESEARCH_USE_MODEL_PLANNING": "true"})
    assert s.live_search_enabled and s.use_model_planning
    assert load_settings({"RESEARCH_SEARCH_USD_PER_CALL": "nan"}).search_usd_per_call == 0.0


def test_empty_key_refuses():
    with pytest.raises(LiveConfigError):
        make(api_key="")


def test_empty_search_host_refuses():
    with pytest.raises(LiveConfigError):
        make(search_host="")


def test_http_endpoint_refuses():
    with pytest.raises(LiveConfigError):
        make(endpoint=f"http://{HOST}/search")


def test_endpoint_host_not_search_host_refuses():
    with pytest.raises(LiveConfigError):
        make(endpoint="https://evil.example/search")


def test_live_without_search_price_refuses():
    for bad in (0, -1, float("nan"), float("inf"), True):
        with pytest.raises(LiveConfigError):
            make(usd_per_call=bad)


def test_valid_response_maps_to_hits():
    live = make()
    hits = live.search("q", 3)
    assert [(h.id, h.title, h.snippet) for h in hits] == [
        ("https://other.example/page", "T", "snippet text")
    ]
    assert live.fetch("https://other.example/page").text == "snippet text"
    with pytest.raises(FetchFailed):
        live.fetch("https://never-seen.example/")


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"results": "x"},
        {"results": [{"title": "T"}]},
        {"results": [{"title": 1, "url": "u", "content": "c"}]},
        {},
    ],
)
def test_schema_mismatch_raises_search_schema_error(bad):
    with pytest.raises(SearchSchemaError):
        make(transport=Transport(response=bad)).search("q", 3)


def test_transport_exception_raises_search_failed_without_the_key():
    for exc in (TimeoutError("timed out"), ConnectionError(f"reset {KEY}"), RuntimeError("503")):
        with pytest.raises(SearchFailed) as e:
            make(transport=Transport(exc=exc)).search("q", 3)
        assert KEY not in str(e.value)


def test_key_never_appears_in_error_text():
    for build in (
        lambda: make(enabled=False),
        lambda: make(search_host=""),
        lambda: make(endpoint="http://x.test/"),
    ):
        with pytest.raises(LiveConfigError) as e:
            build()
        assert KEY not in str(e.value)
    with pytest.raises(SearchSchemaError) as e:
        make(transport=Transport(response={})).search("q", 1)
    assert KEY not in str(e.value)


def test_unlisted_host_url_in_results_is_never_requested():
    t = Transport()
    live = make(transport=t)
    hits = live.search("q", 3)
    live.fetch(hits[0].id)
    assert len(t.calls) == 1 and t.calls[0][0] == ENDPOINT
    assert hits[0].snippet == "snippet text"
    assert t.calls[0][1]["Authorization"] == f"Bearer {KEY}"


def test_httpx_transport_raises_on_non_2xx_and_does_not_follow_redirects():
    import httpx

    def handler(request):
        code = int(request.url.path.strip("/"))
        return httpx.Response(
            code, json={"results": []}, headers={"location": "https://other.example/"}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    send = httpx_transport(5.0, 1000, client=client)
    assert send("https://h.test/200", {}, {}) == {"results": []}
    for code in (302, 503):
        with pytest.raises(httpx.HTTPStatusError):
            send(f"https://h.test/{code}", {}, {})
    small = httpx_transport(5.0, 5, client=client)
    with pytest.raises(ValueError):
        small("https://h.test/200", {}, {})


def test_gateway_model_bad_json_gives_unparsed_reply():
    for text in ("not json", '{"claims": "x"}', '{"claims": [{"claim": "c"}]}', "[]"):
        m = GatewayModel(lambda s, u, n, t=text: (t, (1, 1)), "m")
        r = m.cite("q", [("src-1", "t")])
        assert r.parsed is False and r.usage == (1, 1)
    assert GatewayModel(lambda s, u, n: ('{"queries": []}', (1, 1)), "m").plan("q").parsed is False
    ok = GatewayModel(
        lambda s, u, n: (
            'prefix {"claims": [{"claim": "c", "source_id": "src-1", "quote": "qq"}]} suffix',
            (3, 4),
        ),
        "m",
    )
    r = ok.cite("q", [("src-1", "t")])
    assert r.parsed and r.value[0].source_id == "src-1" and r.usage == (3, 4)
    assert GatewayModel(lambda s, u, n: ('{"queries": ["a", "b"]}', (1, 1)), "m").plan(
        "q"
    ).value == ["a", "b"]


def test_gateway_model_exception_propagates():
    def boom(s, u, n):
        raise RuntimeError("api down")

    with pytest.raises(RuntimeError):
        GatewayModel(boom, "m").cite("q", [])


def test_no_test_opens_a_socket(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket, "socket", refuse)
    live = make()
    assert live.search("q", 3)
    with pytest.raises(SearchFailed):
        make(transport=Transport(exc=OSError("down"))).search("q", 1)
