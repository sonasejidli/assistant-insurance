"""Decide which Qdrant to use and reject incomplete or unsafe settings before anything connects."""

from ipaddress import ip_address
import logging
from urllib.parse import urlsplit


log = logging.getLogger(__name__)
MODES = ("server", "local", "memory")
MEMORY_ENVIRONMENTS = ("development", "test")


def resolve_mode(mode: str, *, url: str, path: str, api_key: str, app_env: str) -> str:
    """Return server, local or memory. QDRANT_PATH on its own selects local, and everything else needs QDRANT_URL."""
    if mode and mode not in MODES:
        raise ValueError(f"QDRANT_MODE must be one of {', '.join(MODES)}")
    mode = mode or ("local" if path and not url else "server")
    if mode == "server":
        if not url:
            raise ValueError("QDRANT_URL is not set. Set it to the address of the Qdrant server, for example http://qdrant:6333. "
                             "To work without a server, set QDRANT_PATH, or QDRANT_MODE=memory with APP_ENV=development.")
        if path:
            raise ValueError("Set either QDRANT_URL or QDRANT_PATH, not both")
        _check_server(url, api_key)
    elif url:
        raise ValueError(f"QDRANT_MODE={mode} cannot be combined with QDRANT_URL")
    elif mode == "local" and not path:
        raise ValueError("QDRANT_MODE=local needs QDRANT_PATH")
    elif mode == "memory":
        if path:
            raise ValueError("QDRANT_MODE=memory cannot be combined with QDRANT_PATH")
        if app_env not in MEMORY_ENVIRONMENTS:
            raise ValueError(f"QDRANT_MODE=memory needs APP_ENV={' or '.join(MEMORY_ENVIRONMENTS)}, not {app_env!r}")
        log.warning("Using in-memory Qdrant. The index is rebuilt at every start and lost at exit.",
                    extra={"event": "qdrant_memory_mode"})
    return mode


def _check_server(url: str, api_key: str) -> None:
    # The messages leave the URL and key out because either may contain a secret.
    parts = host = None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        valid = parts.scheme in {"http", "https"} and parts.port != 0
    except ValueError:
        valid = False
    if not valid or not parts or not host or any(character.isspace() for character in url):
        raise ValueError("QDRANT_URL must look like http://host:6333 or https://host:6333")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("QDRANT_URL must not contain credentials or a query. Use QDRANT_API_KEY for the key.")
    if any(not "!" <= character <= "~" for character in api_key):
        raise ValueError("QDRANT_API_KEY contains spaces or unsupported characters")
    if _is_private(host):
        return
    if not api_key:
        log.warning("QDRANT_API_KEY is not set for a Qdrant server outside the private network")
    elif parts.scheme == "http":
        log.warning("QDRANT_API_KEY is sent unencrypted. Use an https QDRANT_URL.")


def _is_private(host: str) -> bool:
    try:
        return ip_address(host).is_private
    except ValueError:
        return "." not in host or host.endswith((".internal", ".local"))
