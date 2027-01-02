"""Every copier answer for a scaffold render, computed in code from a design and the profile.

    answers(load_design(path), load_profile()) -> {"cloud": "none", ...}

Three sources: the project name and slug from the design, a fixed set that makes a
Python-only flat render, and the union of the listed capabilities' `copier_answers`.

Questions whose `default:` or `when:` reads `_external_data` (the destination's
design.yaml, which a temp render does not have) are all answered here, so none takes a
silent fallback. A capability may override those defaults, but not the fixed set, and two
capabilities may not give one key different values.

Raises `AnswersError` on any of that; exits 2 (through copier_defaults) when Copier cannot
run or refuses the answers.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from copier_defaults import COPIER_YAML, resolve_all
from manifest import Profile

# A Python-only flat render, as the Makefile render targets ask for. Not overridable.
FIXED: Mapping[str, object] = {
    "primary_backend_language": "python",
    "scaffold_full_project": True,
    "use_flat_layout": True,
}

# The other questions that read `_external_data`, at the values a fresh project gets.
EXTERNAL_DEFAULTS: Mapping[str, object] = {
    "cloud": "none",
    "corpus_pipeline_kind": "markdown_jsonl",
    "data_sensitivity": "internal",
    "deployment_target": "local",
    "frontend_backend_topology": "single",
    "frontend_bundler": "next",
    "has_corpus_pipeline": False,
    "has_gradeable_interactions": True,
    "include_frontend": False,
    "include_metric_escalation": True,
    "include_metric_friction": True,
    "include_metric_intent": False,
    "include_metric_language": False,
    "include_ml": False,
    "include_rag_agent": False,
    "include_supabase_db": False,
    "include_ts_rag": False,
    "primary_chat_agent": "lg_agent",
    "rag_impl": "langgraph_vectorstore",
    "ts_agent_framework": "none",
    "vector_backend": "duckdb",
}


class AnswersError(Exception):
    """The design and profile do not give one usable answer set."""


def _capabilities(design: Mapping[str, Any], profile: Profile) -> list[str]:
    components = design.get("components")
    if not isinstance(components, list) or not components:
        raise AnswersError("design has no non-empty `components:` list")
    names: set[str] = set()
    for entry in components:
        if not isinstance(entry, Mapping):
            raise AnswersError("a component is not a mapping")
        if entry.get("class") == "write":
            continue
        name = entry.get("capability")
        if not isinstance(name, str) or name not in profile:
            raise AnswersError(f"{entry.get('id')}: unknown capability {name!r}")
        names.add(name)
    return sorted(names)


def answers(
    design: Mapping[str, Any], profile: Profile, *, copier_yaml: Path = COPIER_YAML
) -> dict[str, object]:
    """The full answer set, keys sorted."""
    project_name = design.get("project_name")
    if not isinstance(project_name, str) or not project_name.strip():
        raise AnswersError("design has no `project_name:`")
    slug = design.get("project_slug") or project_name.lower().replace(" ", "-")
    if not isinstance(slug, str):
        raise AnswersError("`project_slug:` must be a string")

    fixed = {**FIXED, "project_name": project_name, "project_slug": slug}
    chosen: dict[str, tuple[str, object]] = {}
    for capability in _capabilities(design, profile):
        for key, value in profile[capability].copier_answers.items():
            if key in fixed and fixed[key] != value:
                raise AnswersError(
                    f"{capability} sets {key}={value!r}; the scaffold fixes it to {fixed[key]!r}"
                )
            if key in chosen and chosen[key][1] != value:
                other, first = chosen[key]
                raise AnswersError(
                    f"conflicting answers for {key}: {other}={first!r}, {capability}={value!r}"
                )
            chosen[key] = (capability, value)

    result = {**EXTERNAL_DEFAULTS, **{k: v for k, (_, v) in chosen.items()}, **fixed}

    known, _hidden = resolve_all(result, copier_yaml=copier_yaml)
    unknown = sorted(set(result) - set(known))
    if unknown:
        raise AnswersError(f"copier.yaml defines no question named: {', '.join(unknown)}")
    return dict(sorted(result.items()))
