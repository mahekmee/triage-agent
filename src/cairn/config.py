"""Environment-driven settings. No secrets in code, ever."""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass, field


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _i(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _tools(name: str, default: frozenset[str] | str) -> frozenset[str]:
    fallback = default if isinstance(default, str) else ",".join(sorted(default))
    raw = os.environ.get(name, fallback)
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


DEFAULT_TOOLS: frozenset[str] = frozenset(
    {
        "query_logs",
        "list_deploys",
        "get_metric",
        "read_file",
        "search_code",
        "recent_changes",
        "show_change",
        "pickaxe",
        "blame",
    }
)

# USD per 1M tokens. Override for an unlisted/self-hosted model with
# CAIRN_PRICE_INPUT_PER_M / CAIRN_PRICE_OUTPUT_PER_M so the dollar budget
# stays real; otherwise an unknown model is priced at zero (and the step
# and token budgets still bound the run).
MODEL_PRICING: dict[str, dict[str, float]] = {
    "claude-sonnet-4-5": {"input": 3.0, "output": 15.0, "cache_read": 0.30},
    "claude-haiku-4-5": {"input": 1.0, "output": 5.0, "cache_read": 0.10},
    "claude-opus-4-1": {"input": 15.0, "output": 75.0, "cache_read": 1.50},
    "gpt-4o": {"input": 2.5, "output": 10.0, "cache_read": 1.25},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60, "cache_read": 0.075},
    "gemma4:31b-cloud": {"input": 0.0, "output": 0.0, "cache_read": 0.0},
    "llama3.1:8b": {"input": 0.0, "output": 0.0, "cache_read": 0.0},
}


@dataclass
class Settings:
    # "" means no live provider configured: CLI requires an explicit provider
    # or a --replay cassette. There is no fallback canned report.
    provider: str = field(
        default_factory=lambda: os.environ.get("CAIRN_PROVIDER", "").strip().lower()
    )
    model: str = field(default_factory=lambda: os.environ.get("CAIRN_MODEL", "").strip())
    anthropic_api_key: str = field(
        default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY", "")
    )
    # Any OpenAI-compatible endpoint: Ollama, vLLM, LM Studio, OpenRouter...
    base_url: str = field(
        default_factory=lambda: os.environ.get(
            "CAIRN_BASE_URL", "http://127.0.0.1:11434/v1"
        )
    )
    api_key: str = field(default_factory=lambda: os.environ.get("CAIRN_API_KEY", ""))

    # The git repository under investigation. Code tools and read_file are
    # confined here; telemetry fixtures live outside it.
    repo_root: str = field(default_factory=lambda: os.environ.get("CAIRN_REPO", "."))
    fixture_path: str = field(default_factory=lambda: os.environ.get("CAIRN_FIXTURE", ""))
    # Optional plain-files telemetry directory (logs.txt/*.log, deploys.json,
    # metrics.json). When set, the `files` connector replaces the JSON fixture.
    source_dir: str = field(default_factory=lambda: os.environ.get("CAIRN_SOURCE_DIR", ""))
    memory_dir: str = field(
        default_factory=lambda: os.environ.get("CAIRN_MEMORY_DIR", "incidents")
    )

    allowed_tools: frozenset[str] = field(
        default_factory=lambda: _tools("CAIRN_ALLOWED_TOOLS", DEFAULT_TOOLS)
    )
    # run_cmd is the blast radius. Separate switch, default OFF.
    allow_run_cmd: bool = field(
        default_factory=lambda: os.environ.get("CAIRN_ALLOW_RUN_CMD", "").lower()
        in ("1", "true", "yes")
    )

    max_steps: int = field(default_factory=lambda: _i("CAIRN_MAX_STEPS", 25))
    max_cost_usd: float = field(default_factory=lambda: _f("CAIRN_MAX_COST_USD", 1.0))
    tool_timeout_s: float = field(default_factory=lambda: _f("CAIRN_TOOL_TIMEOUT_S", 10.0))

    def resolved_model(self) -> str:
        if self.model:
            return self.model
        if self.provider == "anthropic":
            return "claude-sonnet-4-5"
        return ""

    def price(self) -> dict[str, float]:
        """Effective per-1M-token price for this run."""
        base = dict(MODEL_PRICING.get(self.resolved_model(), {"input": 0.0, "output": 0.0}))
        for key, env_name in (
            ("input", "CAIRN_PRICE_INPUT_PER_M"),
            ("output", "CAIRN_PRICE_OUTPUT_PER_M"),
        ):
            raw = os.environ.get(env_name)
            if raw is not None:
                with contextlib.suppress(ValueError):
                    base[key] = float(raw)
        return base


def load_settings() -> Settings:
    return Settings()
