"""Settings of the agents module. They are read on every call."""

import os
from pathlib import Path

from App.shared.infrastructure.environment import enabled as flag


def enabled() -> bool:
    return flag("AGENTS_ENABLED")


def database_url() -> str:
    return os.environ["DATABASE_URL"]  # the users module checks it at startup


def api_key() -> str:
    return os.getenv("OPENROUTER_API_KEY", "")


def model() -> str:
    return os.getenv("AGENT_LLM_MODEL") or os.getenv("LLM_MODEL", "")


def model_timeout_ms() -> int:
    return _positive("AGENT_LLM_TIMEOUT_MS", 60_000)


def max_output_tokens() -> int:
    return _positive("AGENT_MAX_OUTPUT_TOKENS", 4096)


def workers() -> int:
    return _positive("AGENT_WORKERS", 2)


def early_claim_days() -> int:
    """The default is an assumption that the claims department has not confirmed yet."""
    days = int(os.getenv("AGENT_EARLY_CLAIM_DAYS") or 30)
    if days < 0:
        raise ValueError("AGENT_EARLY_CLAIM_DAYS must not be negative")
    return days


def mcp_servers_file() -> Path | None:
    name = os.getenv("MCP_SERVERS_FILE", "").strip()
    return Path(name) if name else None


def check() -> None:
    """Reject wrong settings at startup instead of during an analysis."""
    if not api_key() or not model():
        raise ValueError("AGENTS_ENABLED needs OPENROUTER_API_KEY and AGENT_LLM_MODEL or LLM_MODEL")
    for read in (model_timeout_ms, max_output_tokens, workers, early_claim_days):
        read()


def _positive(name: str, default: int) -> int:
    value = int(os.getenv(name) or default)
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value
