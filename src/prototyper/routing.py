"""Which model answers which node, and which environment variable holds each provider's key.

Three things can be set, each by a CLI flag or an environment variable (the flag wins):

* the model for every node     `--model M`            `PROTOTYPER_MODEL=M`
* a model for one node         `--route NODE=M`       `PROTOTYPER_ROUTES=NODE=M,NODE=M`
* a provider's key variable    `--key-env PROVIDER=V` `PROTOTYPER_KEY_ENVS=PROVIDER=V,...`

A model's provider comes from its row in `prices.json`, so a model with no price cannot be
routed to at all. `--key-env` takes the NAME of a variable, never a key: the value is read
from the environment inside the port at call time and nowhere else.

Nothing here is stored with the run. `resume` resolves routing again from its own flags
and environment, the same way it resolves the ceiling, so a resumed run can be rerouted.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from prototyper.http_ports import GooglePort, OpenAIPort
from prototyper.ports import AnthropicPort, ModelPort, ModelResult
from prototyper.prices import PROVIDER_BY_MODEL, SOURCES

DEFAULT_MODEL = "claude-sonnet-5-5"
MODEL_ENV, ROUTES_ENV, KEY_ENVS_ENV = "PROTOTYPER_MODEL", "PROTOTYPER_ROUTES", "PROTOTYPER_KEY_ENVS"
# Every `node=` a model call is made under. A route to any other name would never match.
NODES = ("resolve_track", "draft_requirements", "draft_design", "review_design")
_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*\Z")


@dataclass(frozen=True)
class Provider:
    name: str
    key_env: str
    port: Callable[..., ModelPort]


PROVIDERS: dict[str, Provider] = {
    p.name: p
    for p in (
        Provider("anthropic", "ANTHROPIC_API_KEY", AnthropicPort),
        Provider("openai", "OPENAI_API_KEY", OpenAIPort),
        Provider("google", "GOOGLE_API_KEY", GooglePort),
    )
}


class RoutingError(ValueError):
    """A model, node, provider or variable name that cannot be routed. Nothing was built."""


@dataclass(frozen=True)
class Routing:
    model: str = DEFAULT_MODEL
    routes: Mapping[str, str] = field(default_factory=dict)
    key_envs: Mapping[str, str] = field(default_factory=dict)

    def models(self) -> list[str]:
        return sorted({self.model, *self.routes.values()})

    def key_env(self, provider: str) -> str:
        return self.key_envs.get(provider, PROVIDERS[provider].key_env)

    def prices_read(self) -> str:
        """The oldest date any provider in play had its price page read."""
        dates = [SOURCES[provider_of(m)]["read"] for m in self.models()]
        return min(dates)


def provider_of(model: str) -> str:
    try:
        provider = PROVIDER_BY_MODEL[model]
    except KeyError:
        raise RoutingError(
            f"no price for model {model!r}, so it cannot be routed to "
            f"(priced: {', '.join(sorted(PROVIDER_BY_MODEL))})"
        ) from None
    if provider not in PROVIDERS:
        raise RoutingError(f"model {model!r} names provider {provider!r}, which has no port")
    return provider


def _pairs(items: Sequence[str], what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        left, sep, right = item.partition("=")
        if not sep or not left.strip() or not right.strip():
            # The item is not echoed: a key pasted where a variable name belongs stays unprinted.
            raise RoutingError(
                f"{what} takes NAME=VALUE pairs; one given has no '=' or an empty side"
            )
        out[left.strip()] = right.strip()
    return out


def _split(text: str | None) -> list[str]:
    return [part for part in (text or "").split(",") if part.strip()]


def resolve(
    env: Mapping[str, str],
    *,
    model: str | None = None,
    routes: Sequence[str] = (),
    key_envs: Sequence[str] = (),
) -> Routing:
    """The routing for one command: flags over environment over defaults, all validated."""
    chosen = model or env.get(MODEL_ENV, "").strip() or DEFAULT_MODEL
    provider_of(chosen)
    route_map = {**_pairs(_split(env.get(ROUTES_ENV)), ROUTES_ENV), **_pairs(routes, "--route")}
    for node, routed in route_map.items():
        if node not in NODES:
            raise RoutingError(f"unknown node {node!r} in a route (nodes: {', '.join(NODES)})")
        provider_of(routed)
    key_map = {
        **_pairs(_split(env.get(KEY_ENVS_ENV)), KEY_ENVS_ENV),
        **_pairs(key_envs, "--key-env"),
    }
    for provider, variable in key_map.items():
        if provider not in PROVIDERS:
            raise RoutingError(
                f"unknown provider {provider!r} (providers: {', '.join(sorted(PROVIDERS))})"
            )
        if not _ENV_NAME.match(variable):
            raise RoutingError(
                f"the key variable for {provider} must be a variable NAME "
                "(capitals, digits, underscores); the value given was not printed"
            )
    return Routing(model=chosen, routes=route_map, key_envs=key_map)


def build_port(
    model: str, env: Mapping[str, str] | None, routing: Routing, **kwargs: Any
) -> ModelPort:
    provider = provider_of(model)
    return PROVIDERS[provider].port(env, model=model, key_env=routing.key_env(provider), **kwargs)


class RoutedPort:
    """Sends each node to the port its route names, and every other node to the default.

    Cost follows the model that answered: each port stamps its own model on the usage it
    returns, and the meter prices by that.
    """

    name = "routed"
    is_paid = True

    def __init__(self, default: ModelPort, by_node: Mapping[str, ModelPort]):
        self.default = default
        self.by_node = dict(by_node)

    def complete(
        self, *, node: str, system: str, user: str, schema: type[BaseModel]
    ) -> ModelResult:
        port = self.by_node.get(node, self.default)
        return port.complete(node=node, system=system, user=user, schema=schema)


def live_port(env: Mapping[str, str] | None, routing: Routing) -> ModelPort:
    """The unguarded live port for a routing: one port, or a `RoutedPort` over several.
    Ports are shared per model, so two nodes on one model use one port."""
    ports = {m: build_port(m, env, routing) for m in routing.models()}
    if not routing.routes:
        return ports[routing.model]
    return RoutedPort(ports[routing.model], {n: ports[m] for n, m in routing.routes.items()})
