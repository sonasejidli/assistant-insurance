"""The MCP servers of this deployment, read from the JSON file named in MCP_SERVERS_FILE."""

import os
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from App.modules.agents.domain.state import AgentName
from App.modules.agents.infrastructure import settings


ToolName = Literal["get_claim_documents", "get_policy", "find_related_claims"]


class Server(BaseModel):
    """Either a URL or a command that starts the server. Secrets are named here and kept in the environment."""

    model_config = ConfigDict(extra="forbid")
    url: str | None = None
    token_env: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: list[str] = Field(default_factory=list, description="Environment variables passed to the command")
    timeout_seconds: float = Field(default=10, gt=0, le=120)
    tools: dict[AgentName, list[ToolName]] = Field(description="The tools each agent may call. Everything else is refused.")

    @model_validator(mode="after")
    def check(self):
        if bool(self.url) == bool(self.command):
            raise ValueError("Set either url or command")
        if self.url:
            address = urlsplit(self.url)
            if address.scheme != "https" and not (address.scheme == "http" and address.hostname in {"localhost", "127.0.0.1", "::1"}):
                raise ValueError("url must use https, except on this computer")
        if missing := [name for name in (*self.env, *([self.token_env] if self.token_env else [])) if not os.getenv(name)]:
            raise ValueError(f"Environment variables are not set: {', '.join(missing)}")
        return self


class Servers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    servers: dict[str, Server] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check(self):
        offered = [(agent, tool) for server in self.servers.values() for agent, tools in server.tools.items() for tool in tools]
        if len(offered) != len(set(offered)):
            raise ValueError("Two servers offer the same tool to the same agent")
        return self

    def find(self, agent: AgentName, tool: str) -> Server | None:
        return next((server for server in self.servers.values() if tool in server.tools.get(agent, ())), None)


def load_servers() -> Servers:
    path = settings.mcp_servers_file()
    return Servers.model_validate_json(path.read_bytes()) if path else Servers()
