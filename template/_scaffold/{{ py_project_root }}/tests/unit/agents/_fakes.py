"""Model-free scripted stream shared by the agent tests that need the gateway's real loop."""

from __future__ import annotations

from types import SimpleNamespace


class FakeStream:
    """Async context manager standing in for ``client.messages.stream(...)``.

    Same shape as the A9 fake in ``test_llm_client``; ``exited`` records that the upstream
    stream was closed (a disconnect must reach the provider).
    """

    def __init__(
        self,
        response: SimpleNamespace,
        deltas: tuple[str, ...] = ("a", "b"),
        raise_after: Exception | None = None,
    ) -> None:
        self._response = response
        self._deltas = deltas
        self._raise_after = raise_after
        self.exited = False
        self.kwargs: dict = {}

    async def __aenter__(self) -> FakeStream:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.exited = True

    @property
    def text_stream(self):
        async def _gen():
            for delta in self._deltas:
                yield delta
            if self._raise_after is not None:
                raise self._raise_after

        return _gen()

    async def get_final_message(self) -> SimpleNamespace:
        return self._response


def stream_client(fake: FakeStream) -> SimpleNamespace:
    """A client whose ``messages.stream`` records the request kwargs on ``fake.kwargs``.

    Recording matches the duplicates in ``test_llm_client``: a test can assert what the
    gateway sent (model, max_tokens, system), not only what came back.
    """

    def _stream(**kwargs: object) -> FakeStream:
        fake.kwargs.update(kwargs)
        return fake

    return SimpleNamespace(messages=SimpleNamespace(stream=_stream))
