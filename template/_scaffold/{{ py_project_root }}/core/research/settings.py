"""Operator settings for the research loop. Everything risky defaults off.

``live_search_enabled`` and ``use_model_planning`` are true only for the exact string
``true``. Neither is ever derived from a key, a host or a price being present: an env typo or
a leftover key must not turn on a search that spends money and leaves the host.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ResearchSettings:
    live_search_enabled: bool = False
    api_key: str = ""
    search_host: str = ""
    search_usd_per_call: float = 0.0
    use_model_planning: bool = False


def _price(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        return 0.0  # unreadable: live search refuses a price that is not above 0
    return value if math.isfinite(value) else 0.0


def load_settings(environ: Mapping[str, str]) -> ResearchSettings:
    return ResearchSettings(
        live_search_enabled=environ.get("RESEARCH_LIVE_SEARCH", "") == "true",
        api_key=environ.get("RESEARCH_SEARCH_API_KEY", ""),
        search_host=environ.get("RESEARCH_SEARCH_HOST", "").strip(),
        search_usd_per_call=_price(environ.get("RESEARCH_SEARCH_USD_PER_CALL", "")),
        use_model_planning=environ.get("RESEARCH_USE_MODEL_PLANNING", "") == "true",
    )
