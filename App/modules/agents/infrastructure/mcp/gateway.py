"""MCP implementation of the tool gateway port."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
import json
import logging
import os
from typing import Any

import anyio
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from App.modules.agents.application.ports import ToolFailed, Unavailable
from App.modules.agents.domain.state import AgentName
from App.modules.agents.infrastructure.mcp.servers import Server, Servers, load_servers
from App.shared.infrastructure import telemetry


log = logging.getLogger(__name__)
TOOL_CALLS = telemetry.counter("agents.tool.calls", "Calls of a tool server, by agent, tool and outcome")


@asynccontextmanager
async def connect(server: Server) -> AsyncIterator[Client]:
    if server.command:
        environment = {name: os.environ[name] for name in server.env}
        async with Client(StdioServerParameters(command=server.command, args=server.args, env=environment)) as client:
            yield client
    else:
        headers = {"Authorization": f"Bearer {os.environ[server.token_env]}"} if server.token_env else {}
        async with (httpx2.AsyncClient(headers=headers, timeout=server.timeout_seconds) as http,
                    Client(streamable_http_client(server.url or "", http_client=http)) as client):
            yield client


def unreachable(exc: BaseException) -> bool:
    """Tell whether the server did not answer, as opposed to answering with an error. Task groups wrap what went wrong."""
    if isinstance(exc, BaseExceptionGroup):
        return all(unreachable(item) for item in exc.exceptions)
    if isinstance(exc, httpx2.HTTPStatusError):
        return exc.response.status_code >= 500
    return isinstance(exc, (TimeoutError, OSError, httpx2.TransportError))


class McpToolGateway:
    """Opens one connection per call. The agents run in worker threads, so each call may use its own event loop."""

    def __init__(self, servers: Callable[[], Servers] = load_servers, connect=connect):
        self.servers = servers
        self.connect = connect

    def call(self, agent: AgentName, tool: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        server = self.servers().find(agent, tool)
        if server is None:
            return None
        outcome = "error"
        try:
            # The arguments and the reply describe a contract or a person and stay out of the span.
            with telemetry.span(f"tool {tool}", kind="client", attributes={"agent": agent, "tool": tool}):
                result = anyio.run(self._call, server, tool, arguments)
            outcome = "ok"
            return result
        except Exception as exc:
            # The message may quote the request or the reply, so only the type is logged.
            log.warning("MCP tool %s failed for the %s agent (%s)", tool, agent, type(exc).__name__)
            if unreachable(exc):
                raise Unavailable(f"tool:{tool}") from None
            raise ToolFailed(tool) from None
        finally:
            TOOL_CALLS.add(1, {"agent": agent, "tool": tool, "outcome": outcome})

    async def _call(self, server: Server, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        with anyio.fail_after(server.timeout_seconds):
            async with self.connect(server) as client:
                result = await client.call_tool(tool, arguments)
        if result.is_error:
            raise ToolFailed(tool)
        if isinstance(result.structured_content, dict):
            return result.structured_content
        data = json.loads("".join(getattr(block, "text", "") for block in result.content))
        if not isinstance(data, dict):
            raise ToolFailed(tool)
        return data
