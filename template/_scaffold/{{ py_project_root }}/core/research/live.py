"""Live search adapter, documented and unit-tested against a fake transport, never run here.

Seam rules (app-boundaries section 5): https only; the endpoint host must equal the single
``search_host`` setting; the key comes from the environment settings, goes only in a header and
never in a log line or an exception text; an empty key or host, a disabled flag or a missing
price refuses at construction. Snippets only: ``fetch`` returns the ``content`` stored from the
search response and makes no request, and a result ``url`` is data, never requested. The
response is checked against a strict schema; a mismatch is ``SearchSchemaError``, never
"no results". The response shape is a guess from documentation that disagreed with itself;
check it at the first approved live run.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from core.research.ports import Document, FetchFailed, Hit, SearchFailed, SearchSchemaError

Transport = Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]]
DEFAULT_ENDPOINT = "https://api.tavily.com/search"


class LiveConfigError(ValueError):
    """The live adapter refuses to build (contract 6: missing configuration changes nothing)."""


class LiveSearch:
    def __init__(
        self,
        enabled: bool,
        api_key: str,
        search_host: str,
        usd_per_call: float,
        transport: Transport,
        endpoint: str = DEFAULT_ENDPOINT,
    ):
        if enabled is not True:
            raise LiveConfigError("live search is not enabled")
        if not api_key:
            raise LiveConfigError("no search API key set")
        if not search_host:
            raise LiveConfigError("no search host set")
        if (
            isinstance(usd_per_call, bool)
            or not isinstance(usd_per_call, (int, float))
            or not math.isfinite(usd_per_call)
            or usd_per_call <= 0
        ):
            raise LiveConfigError("search price per call must be finite and above 0")
        parts = urlsplit(endpoint)
        if parts.scheme != "https":
            raise LiveConfigError("the search endpoint must be https")
        if (parts.hostname or "") != search_host:
            raise LiveConfigError("the search endpoint host must equal search_host")
        self._key = api_key
        self._endpoint = endpoint
        self._transport = transport
        self.usd_per_call = float(usd_per_call)
        self._content: dict[str, str] = {}

    def search(self, query: str, k: int) -> list[Hit]:
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        try:
            data = self._transport(self._endpoint, headers, {"query": query, "max_results": k})
        except Exception as exc:  # the key is never in the text we raise
            raise SearchFailed(f"search transport failed: {type(exc).__name__}") from None
        results = self._check(data)
        hits: list[Hit] = []
        for item in results[: max(k, 0)]:
            url = item["url"]
            if url in self._content:
                continue
            self._content[url] = item["content"]
            hits.append(Hit(url, item["title"], item["content"]))
        return hits

    @staticmethod
    def _check(data: Any) -> list[dict[str, str]]:
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise SearchSchemaError("search response has no results list")
        for item in data["results"]:
            if not isinstance(item, dict) or not all(
                isinstance(item.get(f), str) for f in ("title", "url", "content")
            ):
                raise SearchSchemaError(
                    "a search result does not have title, url and content strings"
                )
        return data["results"]

    def fetch(self, doc_id: str) -> Document:
        if doc_id not in self._content:
            raise FetchFailed(f"unknown result {doc_id!r}")
        return Document(doc_id, self._content[doc_id])


def httpx_transport(timeout_s: float, max_bytes: int, client: Any = None) -> Transport:
    """A transport over httpx: timeout set, redirects not followed, non-2xx raises, size capped."""

    def send(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        import httpx  # lazy: the offline path never needs it

        http = client or httpx.Client(timeout=timeout_s, follow_redirects=False)
        response = http.post(url, headers=headers, json=body)
        response.raise_for_status()
        if len(response.content) > max_bytes:
            raise ValueError("search response over the size cap")
        return response.json()

    return send
