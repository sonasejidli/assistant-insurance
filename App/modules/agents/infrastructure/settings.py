"""Settings of the agents module. They are read on every call."""

import os
from pathlib import Path
import tempfile

from App.modules.agents.domain.retry import RetryPolicy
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


def broker_url() -> str:
    """The address holds the password of the broker, so it is never logged."""
    return os.getenv("RABBITMQ_URL", "")


def retry_policy() -> RetryPolicy:
    """The waits between the attempts to handle an event. Their number sets how many attempts there are."""
    delays = tuple(float(item) for item in (os.getenv("EVENT_RETRY_DELAYS_SECONDS") or "10,60,300").split(","))
    jitter = float(os.getenv("EVENT_RETRY_JITTER") or 0.2)
    if not delays or min(delays) <= 0 or not 0 <= jitter < 1:
        raise ValueError("EVENT_RETRY_DELAYS_SECONDS needs positive numbers and EVENT_RETRY_JITTER a share below 1")
    return RetryPolicy(delays, jitter)


def outbox_poll_seconds() -> float:
    return _positive("OUTBOX_POLL_MS", 1000) / 1000


def outbox_batch() -> int:
    return _positive("OUTBOX_BATCH", 50)


def breaker_failures() -> int:
    return _positive("BREAKER_FAILURES", 5)


def breaker_cooldown_seconds() -> float:
    return float(_positive("BREAKER_COOLDOWN_SECONDS", 30))


def statement_timeout_ms() -> int:
    return _positive("AGENT_DB_STATEMENT_TIMEOUT_MS", 30_000)


def shutdown_seconds() -> float:
    """How long a stopping worker lets running work finish. Unfinished events return to their queue."""
    return float(_positive("WORKER_SHUTDOWN_SECONDS", 120))


def metrics_seconds() -> float:
    return float(_positive("EVENT_METRICS_SECONDS", 60))


def heartbeat_file() -> Path:
    """A worker or relay touches this file while it is connected. The container health check reads its age."""
    return Path(os.getenv("WORKER_HEARTBEAT_FILE") or Path(tempfile.gettempdir()) / "claims-worker.alive")


def check() -> None:
    """Reject wrong settings at startup instead of during an analysis."""
    if not api_key() or not model():
        raise ValueError("AGENTS_ENABLED needs OPENROUTER_API_KEY and AGENT_LLM_MODEL or LLM_MODEL")
    for read in (model_timeout_ms, max_output_tokens, workers, early_claim_days):
        read()


def check_events() -> None:
    """What the relay and the workers need. The API only writes to the database and needs none of it."""
    if not enabled():
        raise ValueError("AGENTS_ENABLED is off, so there are no events to handle")
    if not broker_url():
        raise ValueError("Set RABBITMQ_URL, for example amqp://user:password@rabbitmq:5672/%2F")
    for read in (retry_policy, outbox_poll_seconds, outbox_batch, breaker_failures, breaker_cooldown_seconds,
                 statement_timeout_ms, shutdown_seconds, metrics_seconds, workers):
        read()


def _positive(name: str, default: int) -> int:
    value = int(os.getenv(name) or default)
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value
