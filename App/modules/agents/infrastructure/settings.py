"""Settings of the agents module. They are read on every call."""

import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from App.modules.agents.domain.retry import RetryPolicy
from App.shared.infrastructure.environment import enabled as flag


def enabled() -> bool:
    return flag("AGENTS_ENABLED")


def database_url() -> str:
    return os.environ["DATABASE_URL"]  # the users module checks it at startup


def api_key() -> str:
    return os.getenv("OPENROUTER_API_KEY", "")


def model_url() -> str | None:
    """Another address for the model provider, such as a gateway of the company. Nothing means the provider itself.

    The text of claims is sent there, so it has to be HTTPS. Plain HTTP is accepted only for a name without a dot,
    which is a container or a service in the same network, or this computer.
    """
    url = os.getenv("OPENROUTER_API_BASE", "").strip()
    if not url:
        return None
    parts = urlsplit(url)
    inside = bool(parts.hostname) and ("." not in str(parts.hostname) or parts.hostname == "127.0.0.1")
    if parts.scheme != "https" and not (parts.scheme == "http" and inside):
        raise ValueError("OPENROUTER_API_BASE must be an https:// address")
    return url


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


def database_read_url() -> str:
    """A read replica for lists, or nothing. Changes and everything that must be current use DATABASE_URL."""
    url = os.getenv("DATABASE_READ_URL", "").strip()
    if url and not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("DATABASE_READ_URL must start with postgresql://")
    return url


def read_max_lag_seconds() -> float:
    """A replica that is further behind than this is not read."""
    seconds = float(os.getenv("DATABASE_READ_MAX_LAG_SECONDS") or 2)
    if seconds < 0:
        raise ValueError("DATABASE_READ_MAX_LAG_SECONDS must not be negative")
    return seconds


def db_pool_size() -> int:
    """The most pooled connections of this module in one process. 0 opens one per transaction, as before pooling."""
    size = int(os.getenv("DB_POOL_SIZE") or 4)
    if size < 0:
        raise ValueError("DB_POOL_SIZE must not be negative")
    return size


def queues() -> tuple[str, ...]:
    """The work queues that a worker of this process takes events from."""
    names = tuple(name.strip() for name in (os.getenv("WORKER_QUEUES") or "analysis,finalization").split(",") if name.strip())
    if not names or set(names) - {"analysis", "finalization"}:
        raise ValueError("WORKER_QUEUES may name analysis and finalization, separated by a comma")
    return names


def prefetch() -> int:
    """Unacknowledged events the broker hands to one worker per queue. By default as many as it works on at a time."""
    return _positive("EVENT_PREFETCH", workers())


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
    for read in (model_url, model_timeout_ms, max_output_tokens, workers, early_claim_days):
        read()


def check_events() -> None:
    """What the relay and the workers need. The API only writes to the database and needs none of it."""
    if not enabled():
        raise ValueError("AGENTS_ENABLED is off, so there are no events to handle")
    if not broker_url():
        raise ValueError("Set RABBITMQ_URL, for example amqp://user:password@rabbitmq:5672/%2F")
    for read in (retry_policy, outbox_poll_seconds, outbox_batch, breaker_failures, breaker_cooldown_seconds,
                 statement_timeout_ms, shutdown_seconds, metrics_seconds, workers, queues, prefetch, database_read_url,
                 read_max_lag_seconds, db_pool_size):
        read()


def _positive(name: str, default: int) -> int:
    value = int(os.getenv(name) or default)
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value
