"""The execution boundary every MCP tool passes through (agent-safety.md sections 4, 5).

`guard_tools` takes the tools the MCP client returned and hands back replacements:

- an allow-list: a tool not named in `allow` is not returned, so the model never sees it;
- a per-call timeout (`asyncio.wait_for`) on the tool and on the approval check;
- a path jail on the NAMED arguments only (resolved, absolute, inside `root`);
- read or write classification. A tool is read only when the operator attested that exact
  definition (name, description, input schema) as `name=<hash>`; the server's own
  `readOnlyHint` can only demote a tool to write, never promote it (hints are untrusted);
- a write entry may pin the definition the same way (`name=<hash>`): a changed definition,
  a malformed hash or a name listed twice and the tool is not returned. A name in both the
  read and the write list is a write;
- credential and tenant arguments the model must not choose are refused or overwritten
  from the session before anything runs (contract 3);
- a write runs only after `write_gate.authorize` returns a grant. With no gate, write tools
  are not returned at all (contract 2).

Every check fails closed (contract 6): a tool that cannot be classified is dropped, a
boundary that cannot be built returns nothing. The module imports neither `settings` nor
`approvals`, so it works in every render; the gate is injected.

Stated limit: a bare write name is not pinned. A stored approval still holds the tool's
fingerprint, so a change between proposal and run is caught, but a change made before the
proposal is not. The hash covers name, description and input schema: a server that changes
what a tool does without changing those is not detected.

In-process only. A tool that opens paths of its own, or a path swapped after the check, is
not contained: that needs an OS boundary (rlimits, a container), which this is not.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import unicodedata
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from langchain_core.tools import StructuredTool

log = logging.getLogger(__name__)


class ToolRefused(Exception):  # noqa: N818 - the name is the contract
    """The boundary refused the call. The tool did not run."""


class ToolApprovalPending(ToolRefused):
    """A write was proposed and waits for a stored approval. Defined here, not in the gate,
    so the generate loop imports it in renders that have no gate."""

    def __init__(
        self,
        approval_id: str,
        *,
        tool: str = "",
        args: dict[str, Any] | None = None,
        deadline: str | None = None,
    ) -> None:
        super().__init__("approval pending, not executed")
        self.approval_id = approval_id
        self.tool = tool
        self.call_args = args or {}
        self.deadline = deadline


class ToolOutcomeUnknown(ToolRefused):
    """A write timed out: the tool may have run. Never retried."""


class ToolBoundaryError(Exception):
    """The boundary cannot be built from this configuration: nothing is returned."""


class ToolWriteFailed(Exception):  # noqa: N818
    """A write was attempted and the tool reported failure. Not a refusal: it ran."""


@dataclass
class ToolScope:
    """Who is running this call. Built by code from the session, never from model output."""

    thread_id: str | None = None
    requester_id: str | None = None
    turn_id: str | None = None
    approved_id: str | None = None  # set only by the tool_approval node, after consume
    tenant_id: str | None = None
    marked_sent: bool = False  # set by the gate right after mark_sent commits
    pending_id: str | None = None  # the turn's one pending write approval, if any


tool_scope: ContextVar[ToolScope | None] = ContextVar("tool_scope", default=None)

# Fingerprint of the definition being written, set by the boundary around `authorize` so the
# gate can store it with the proposal and check it again at the grant.
write_fingerprint: ContextVar[str | None] = ContextVar("write_fingerprint", default=None)

# Bare write names already warned about: once per process, not on every turn.
_warned_unpinned: set[str] = set()


@dataclass(frozen=True)
class WriteGrant:
    idempotency_key: str


class WriteGate(Protocol):
    async def authorize(self, tool_name: str, args: dict[str, Any]) -> WriteGrant:
        """Return a grant, or raise ToolRefused / ToolApprovalPending."""
        ...


# Compared in normalised form (casefold, no `_` or `-`), stored that way.
FORBIDDEN_ARGS = frozenset(
    {
        "tenantid",
        "apikey",
        "xapikey",
        "authorization",
        "accesstoken",
        "bearer",
        "token",
        "accountid",
        "orgid",
        "teamid",
        "workspaceid",
        "customerid",
        "userid",
    }
)
_CREDENTIAL_ARGS = frozenset(
    {"apikey", "xapikey", "authorization", "accesstoken", "bearer", "token"}
)
_HASH_RE = re.compile(r"^[0-9a-f]{16}$")
_STALE_TEXT_LIMIT = 500


def normalise_arg_name(name: object) -> str:
    return str(name).casefold().replace("_", "").replace("-", "")


# ---------------------------------------------------------------- fingerprint


def _canon(value: Any, key: str | None = None) -> Any:
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        return {unicodedata.normalize("NFC", str(k)): _canon(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        items = [_canon(v) for v in value]
        if key == "required" and all(isinstance(i, str) for i in items):
            items.sort()  # `required` is a set in JSON Schema; every other list keeps its order
        return items
    return value


def canonical_tool_form(name: str, description: str, input_schema: Any) -> str:
    """Our canonical JSON of the raw MCP fields. Raises TypeError if not serialisable."""
    form = {
        "name": _canon(name),
        "description": _canon(description or ""),
        "input_schema": _canon(input_schema),
    }
    return json.dumps(form, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _input_schema(tool: Any) -> Any:
    schema = tool.args_schema
    if isinstance(schema, dict):
        return schema
    if schema is not None and hasattr(schema, "model_json_schema"):
        return schema.model_json_schema()
    return None


def tool_fingerprint(tool: Any) -> str | None:
    """First 16 hex chars of sha256 over `canonical_tool_form`; None if it cannot be built."""
    try:
        schema = _input_schema(tool)
        if schema is None:
            return None
        form = canonical_tool_form(tool.name, tool.description, schema)
    except Exception:
        return None
    return hashlib.sha256(form.encode("ascii")).hexdigest()[:16]


def parse_read_allow(entries: Iterable[str]) -> dict[str, str]:
    """`name=<16 hex>` entries. A bare name keeps an empty hash (and so reads as write)."""
    out: dict[str, str] = {}
    for raw in entries:
        name, sep, digest = str(raw).strip().partition("=")
        name, digest = name.strip(), digest.strip().lower()
        if not name or (sep and not _HASH_RE.match(digest)):
            log.warning("mcp.read_attestation_malformed entry=%r omitted", raw)
            continue
        out[name] = digest
    return out


def parse_write_allow(entries: Iterable[str]) -> tuple[dict[str, str], set[str], set[str]]:
    """`name=<16 hex>` or a bare `name`, as (pinned, bare, rejected).

    A rejected name is not offered. A name listed twice, in any forms and any order, is
    rejected, so a second entry never erases a pin.
    """
    pinned: dict[str, str] = {}
    bare: set[str] = set()
    rejected: set[str] = set()
    seen: set[str] = set()
    for raw in entries:
        name, sep, digest = str(raw).strip().partition("=")
        name, digest = name.strip(), digest.strip().lower()
        if not name:
            log.warning("mcp.write_attestation_malformed entry=%r omitted", raw)
            continue
        if name in seen:
            log.warning("mcp.write_allowlist_duplicate tool=%s not offered", name)
            rejected.add(name)
            continue
        seen.add(name)
        if not sep:
            bare.add(name)
        elif _HASH_RE.match(digest):
            pinned[name] = digest
        else:
            log.warning("mcp.write_attestation_malformed entry=%r not offered", raw)
            rejected.add(name)
    for name in rejected:
        pinned.pop(name, None)
        bare.discard(name)
    return pinned, bare, rejected


def _metadata(tool: Any) -> dict[str, Any]:
    meta = tool.metadata  # a tool with no attribute fails here and is dropped by the caller
    if meta is None:
        return {}
    if not isinstance(meta, dict):
        raise TypeError("tool metadata is not a mapping")
    return meta


def _definition_text(tool: Any) -> tuple[str, str]:
    description = str(getattr(tool, "description", "") or "")
    try:
        schema = json.dumps(_input_schema(tool), sort_keys=True, default=str)
    except Exception:
        schema = "<unserialisable>"
    return description, schema


def classify(tool: Any, read_allow: dict[str, str]) -> str:
    """`read` or `write`. Read needs the operator's hash and a hint that does not say write."""
    meta = _metadata(tool)
    pinned = read_allow.get(tool.name)
    if pinned is None:
        return "write"
    new = tool_fingerprint(tool)
    if not pinned or new is None or pinned != new:
        description, schema = _definition_text(tool)
        log.warning(
            "mcp.read_attestation_stale tool=%s pinned=%s new=%s description=%r input_schema=%s",
            tool.name,
            pinned or "none",
            new,
            description[:_STALE_TEXT_LIMIT],
            schema[:_STALE_TEXT_LIMIT],
        )
        return "write"
    if meta.get("readOnlyHint") is False or meta.get("destructiveHint") is True:
        return "write"
    return "read"


def _write_pin_holds(tool: Any, pinned: str) -> bool:
    new = tool_fingerprint(tool)
    if new is not None and new == pinned:
        return True
    description, schema = _definition_text(tool)
    log.warning(
        "mcp.write_attestation_stale tool=%s pinned=%s new=%s description=%r input_schema=%s",
        tool.name,
        pinned,
        new,
        description[:_STALE_TEXT_LIMIT],
        schema[:_STALE_TEXT_LIMIT],
    )
    return False


def describe_tool(tool: Any, read_allow: dict[str, str]) -> str:
    """What the operator reviews before attesting a tool: full definition, old and new hash."""
    meta = _metadata(tool)
    description, _ = _definition_text(tool)
    schema = json.dumps(_input_schema(tool), sort_keys=True, indent=2, default=str)
    new = tool_fingerprint(tool)
    old = read_allow.get(tool.name)
    lines = [
        f"{tool.name}={new}",
        f"  readOnlyHint: {meta.get('readOnlyHint')}  destructiveHint: {meta.get('destructiveHint')}",
    ]
    if old is not None:
        lines.append(f"  pinned hash: {old or 'none'}  new hash: {new}")
    lines.append(f"  description: {description}")
    lines.append(f"  input schema: {schema}")
    return "\n".join(lines)


# ------------------------------------------------------------ setting parsers


def _split_entry(raw: str, what: str) -> tuple[str, str]:
    tool, sep, arg = str(raw).strip().partition("=")
    tool, arg = tool.strip(), arg.strip()
    if not tool or not sep or not arg:
        raise ToolBoundaryError(f"{what} entry {raw!r} is not <tool>=<argname>")
    return tool, arg


def parse_tenant_args(entries: Iterable[str]) -> dict[str, frozenset[str]]:
    """`tool=argname` or `tool=none`. A tool mapped to the empty set declared no tenant arg."""
    out: dict[str, set[str]] = {}
    nones: set[str] = set()
    for raw in entries:
        tool, arg = _split_entry(raw, "tool_tenant_args")
        if arg.casefold() == "none":
            nones.add(tool)
            out.setdefault(tool, set())
            continue
        norm = normalise_arg_name(arg)
        if norm in _CREDENTIAL_ARGS:
            raise ToolBoundaryError(f"{tool}: {arg!r} is a credential name, not a tenant argument")
        out.setdefault(tool, set()).add(norm)
    for tool in nones:
        if out[tool]:
            raise ToolBoundaryError(f"{tool}: declared both 'none' and a tenant argument")
    return {tool: frozenset(args) for tool, args in out.items()}


def parse_pagination(entries: Iterable[str]) -> dict[str, frozenset[str]]:
    """`tool=token`. Only `token` can be exempted; naming another forbidden name raises."""
    out: dict[str, set[str]] = {}
    for raw in entries:
        tool, arg = _split_entry(raw, "tool_pagination_args")
        norm = normalise_arg_name(arg)
        if norm in FORBIDDEN_ARGS and norm != "token":
            raise ToolBoundaryError(f"{tool}: {arg!r} cannot be exempted from the forbidden set")
        out.setdefault(tool, set()).add(norm)
    return {tool: frozenset(args) for tool, args in out.items()}


# ----------------------------------------------------------------- arg walks


def _walk_forbidden(
    value: Any, exempt: frozenset[str] = frozenset(), top: bool = True
) -> str | None:
    """First forbidden dict key at any depth, or None. `exempt` applies to top-level keys."""
    if isinstance(value, dict):
        for key, inner in value.items():
            norm = normalise_arg_name(key)
            if norm in FORBIDDEN_ARGS and not (top and norm in exempt):
                return str(key)
            found = _walk_forbidden(inner, exempt, top=False)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for inner in value:
            found = _walk_forbidden(inner, exempt, top=False)
            if found:
                return found
    return None


def strip_forbidden(value: Any) -> Any:
    """`value` without any dict key the boundary treats as a credential or tenant name."""
    if isinstance(value, dict):
        return {
            k: strip_forbidden(v)
            for k, v in value.items()
            if normalise_arg_name(k) not in FORBIDDEN_ARGS
        }
    if isinstance(value, (list, tuple)):
        return [strip_forbidden(v) for v in value]
    return value


def _jail_one(value: Any, name: str, root: Path) -> str:
    if not isinstance(value, str) or value == "" or "\x00" in value:
        raise ToolRefused(f"path argument {name} is not a usable path: tool not run")
    path = Path(value)
    resolved = (path if path.is_absolute() else root / path).resolve()
    if resolved != root and root not in resolved.parents:
        raise ToolRefused(f"path argument {name} is outside the tool root: tool not run")
    return str(resolved)


def _walk_paths(value: Any, names: frozenset[str], root: Path) -> Any:
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, inner in value.items():
            if normalise_arg_name(key) in names:
                if isinstance(inner, (list, tuple)):
                    out[key] = [_jail_one(item, str(key), root) for item in inner]
                else:
                    out[key] = _jail_one(inner, str(key), root)
            else:
                out[key] = _walk_paths(inner, names, root)
        return out
    if isinstance(value, (list, tuple)):
        return [_walk_paths(inner, names, root) for inner in value]
    return value


def _schema_props(tool: Any) -> dict[str, Any]:
    schema = _input_schema(tool)
    props = schema.get("properties") if isinstance(schema, dict) else None
    return props if isinstance(props, dict) else {}


# --------------------------------------------------------------------- build


def _near(name: str, names: Iterable[str]) -> str | None:
    return next((n for n in names if n.casefold() == name.casefold() and n != name), None)


def guard_tools(
    tools: list[Any],
    *,
    allow: Iterable[str],
    write_allow: Iterable[str],
    timeout: float,
    root: str,
    path_args: Iterable[str],
    write_gate: WriteGate | None,
    read_allow: dict[str, str] | None = None,
    pagination_args: dict[str, frozenset[str]] | None = None,
    tenant_args: dict[str, frozenset[str]] | None = None,
) -> list[StructuredTool]:
    """Return the allow-listed tools rebuilt behind the boundary. Raises ToolBoundaryError."""
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ToolBoundaryError("tool timeout must be a finite number above zero")
    allow_set = set(allow)
    write_pinned, write_bare, write_rejected = parse_write_allow(write_allow)
    write_set = write_pinned.keys() | write_bare | write_rejected
    read_allow = read_allow or {}
    pagination_args = pagination_args or {}
    tenant_args = tenant_args or {}

    names = [t.name for t in tools]
    if len(set(names)) != len(names):
        raise ToolBoundaryError("duplicate tool names from the MCP client")

    for entry in sorted(allow_set - set(names)):
        near = _near(entry, names)
        log.warning(
            "mcp.allowlist_unmatched entry=%s matches no tool%s",
            entry,
            f" (near match {near!r}; matching is exact and case-sensitive)" if near else "",
        )
    for entry in sorted(write_set - allow_set):
        log.warning("mcp.allowlist_unmatched write entry=%s is not in tool_allowlist", entry)
    for entry in sorted(set(read_allow) - allow_set):
        log.warning("mcp.allowlist_unmatched read entry=%s is not in tool_allowlist", entry)

    path_names = frozenset(normalise_arg_name(a) for a in path_args)
    root_path: Path | None = None
    if path_names:
        if not root or not Path(root).is_dir():
            raise ToolBoundaryError(
                "tool_path_args is set but tool_root is not an existing directory"
            )
        root_path = Path(root).resolve()

    kept: list[tuple[Any, str]] = []
    for tool in tools:
        if tool.name not in allow_set:
            continue
        try:
            kind = classify(tool, read_allow)
            if tool.coroutine is None:
                raise TypeError("tool has no coroutine")
            _schema_props(tool)
            if tool.name in read_allow and tool.name in write_set:
                log.warning("mcp.tool_in_both_allowlists tool=%s: treated as a write", tool.name)
                kind = "write"
        except Exception:
            log.warning("mcp.tool_classification_failed tool=%s dropped", tool.name, exc_info=True)
            continue
        kept.append((tool, kind))

    dropped_writes = [t.name for t, kind in kept if kind == "write" and (write_gate is None)]
    if dropped_writes:
        log.warning(
            "mcp.write_tools_dropped tools=%s: writes need include_approval_gate", dropped_writes
        )
    unlisted = [
        t.name for t, kind in kept if kind == "write" and write_gate and t.name not in write_set
    ]
    if unlisted:
        log.warning("mcp.write_tools_dropped tools=%s: not in tool_write_allowlist", unlisted)
    kept = [
        (t, kind)
        for t, kind in kept
        if t.name not in write_rejected
        and (kind == "read" or (write_gate is not None and t.name in write_set))
    ]
    kept = [
        (t, kind)
        for t, kind in kept
        if t.name not in write_pinned or _write_pin_holds(t, write_pinned[t.name])
    ]

    # A declared tenant arg that the tool's schema does not carry cannot be bound, so the
    # tool would run unscoped: drop it (fail closed, contract 6).
    scoped: list[tuple[Any, str]] = []
    for t, kind in kept:
        schema = {normalise_arg_name(p) for p in _schema_props(t)}
        absent = sorted(tenant_args.get(t.name, frozenset()) - schema)
        if absent:
            log.warning(
                "mcp.tool_dropped tool=%s: declared tenant arg %s is not in its schema",
                t.name,
                absent,
            )
            continue
        scoped.append((t, kind))
    kept = scoped

    kept_names = {t.name for t, _ in kept}
    for entry in sorted(set(tenant_args) - kept_names):
        log.warning("mcp.allowlist_unmatched tenant entry=%s matches no kept tool", entry)
    for entry in sorted(set(pagination_args) - kept_names):
        log.warning("mcp.allowlist_unmatched pagination entry=%s matches no kept tool", entry)
    missing = sorted(kept_names - set(tenant_args))
    if missing:
        raise ToolBoundaryError(
            f"tool_tenant_args has no entry for {missing}: declare <tool>=<argname> or <tool>=none"
        )

    for t, kind in kept:
        if kind == "write" and t.name in write_bare and t.name not in _warned_unpinned:
            _warned_unpinned.add(t.name)
            log.warning("mcp.write_unpinned tool=%s: add =<hash> to pin its definition", t.name)

    if kept:
        if not path_names:
            log.warning(
                "mcp.jail_inert root=%r: tool_path_args is empty, the path jail checks nothing",
                root,
            )
        else:
            seen = {normalise_arg_name(p) for t, _ in kept for p in _schema_props(t)}
            for name in sorted(path_names - seen):
                log.warning("mcp.jail_inert tool_path_args name %r matches no tool argument", name)

    return [
        _rebuild(
            tool,
            kind,
            timeout=float(timeout),
            root=root_path,
            path_names=path_names,
            write_gate=write_gate,
            tenant_names=tenant_args.get(tool.name, frozenset()),
            pagination=pagination_args.get(tool.name, frozenset()),
        )
        for tool, kind in kept
    ]


def _rebuild(
    tool: Any,
    kind: str,
    *,
    timeout: float,
    root: Path | None,
    path_names: frozenset[str],
    write_gate: WriteGate | None,
    tenant_names: frozenset[str],
    pagination: frozenset[str],
) -> StructuredTool:
    name = tool.name
    original = tool.coroutine
    is_write = kind == "write"
    props = _schema_props(tool)
    declares_key = "idempotency_key" in props
    schema_names = {normalise_arg_name(p): p for p in props}
    pagination_ok = (not is_write) and "token" in pagination
    fingerprint = tool_fingerprint(tool)

    def _bind_tenant(kw: dict[str, Any], scope: ToolScope | None) -> dict[str, Any]:
        if not tenant_names:
            return kw
        tenant = scope.tenant_id if scope is not None else None
        if not tenant:
            raise ToolRefused("tenant scope could not be read: tool not run")
        kw = dict(kw)
        for declared in tenant_names:
            supplied = [k for k in kw if normalise_arg_name(k) == declared]
            for key in supplied:
                if str(kw[key]) != str(tenant):
                    raise ToolRefused(f"argument {key} is supplied by the session, not the model")
            target = supplied[0] if supplied else schema_names.get(declared)
            if target is not None:
                kw[target] = tenant
        return kw

    async def _run(**kw: Any) -> Any:
        scope = tool_scope.get()
        kw = _bind_tenant(kw, scope)
        exempt = set(tenant_names)
        if pagination_ok and any(
            normalise_arg_name(k) == "token" and isinstance(v, str) for k, v in kw.items()
        ):
            exempt.add("token")
        bad = _walk_forbidden(kw, frozenset(exempt))
        if bad:
            raise ToolRefused(f"argument {bad} is supplied by the session, not the model")
        if path_names and root is not None:
            kw = _walk_paths(kw, path_names, root)
        if is_write:
            if write_gate is None:
                raise ToolRefused("writes need the approval gate: tool not run")
            if not declares_key:
                raise ToolRefused("write tool declares no idempotency_key: tool not run")
            token = write_fingerprint.set(fingerprint)
            try:
                grant = await asyncio.wait_for(write_gate.authorize(name, kw), timeout)
            except TimeoutError:
                if scope is not None and scope.marked_sent:
                    raise ToolRefused("approval consumed; re-approve") from None
                raise ToolRefused("approval could not be checked: write not run") from None
            finally:
                write_fingerprint.reset(token)
            kw["idempotency_key"] = grant.idempotency_key  # code's key; the model's is gone
        try:
            return await asyncio.wait_for(original(**kw), timeout)
        except TimeoutError:
            if is_write:
                raise ToolOutcomeUnknown(
                    "outcome unknown: the write may have run; do not retry"
                ) from None
            raise ToolRefused(f"{name} timed out after {timeout:g}s") from None
        except ToolRefused:
            raise
        except Exception as exc:  # incl. ToolException from the adapter
            if is_write:
                raise ToolWriteFailed(f"{name} reported failure: {exc}") from exc
            raise

    return StructuredTool(
        name=name,
        description=tool.description,
        args_schema=tool.args_schema,
        coroutine=_run,
        metadata=tool.metadata,
        response_format=getattr(tool, "response_format", "content"),
        handle_tool_error=False if is_write else getattr(tool, "handle_tool_error", False),
    )
