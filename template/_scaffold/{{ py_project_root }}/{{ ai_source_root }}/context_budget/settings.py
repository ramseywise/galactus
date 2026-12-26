from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class ContextBudgetSettings(BaseSettings):
    """Token-budget settings for context_budget/ — separate from each agent's
    own Settings class since budget tracking is cross-agent (any present agent
    wraps its calls with the same budget tracker). Same convention as
    observability/settings.py's ObservabilitySettings."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # Maximum context-window tokens before compaction fires.
    # Current Claude windows (claude-haiku-5-5, claude-sonnet-5-5) are 1M;
    # this caps a turn well below that to bound per-turn cost,
    # with headroom for the compaction summary itself.
    max_context_tokens: int = 180_000

    # Fraction of max_context_tokens at which the compaction trigger fires.
    # 0.8 → fire when used ≥ 80 % of the window.
    compaction_threshold: float = 0.8

    # Log per-category breakdowns (system / history / tools / scratch) at INFO.
    log_token_categories: bool = True


settings = ContextBudgetSettings()
