"""The MCP gateway against real MCP servers: in this process, as a command and over HTTP."""

import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import anyio
from mcp import Client
from mcp.server import MCPServer
from pydantic import ValidationError
from starlette.responses import PlainTextResponse
import uvicorn

from App.modules.agents.application.ports import ToolFailed, Unavailable
from App.modules.agents.infrastructure.mcp.gateway import McpToolGateway
from App.modules.agents.infrastructure.mcp.servers import Servers, load_servers


def setUpModule():
    """The server of the MCP library changes the logging of the whole process."""
    root = logging.getLogger()
    unittest.addModuleCleanup(setattr, root, "handlers", root.handlers[:])
    unittest.addModuleCleanup(root.setLevel, root.level)


SERVER = """
import os
from mcp.server import MCPServer
server = MCPServer("insurer", log_level="CRITICAL")

@server.tool()
def get_policy(policy_number: str) -> dict:
    return {"policy_number": policy_number, "text": os.environ.get("INSURER_KEY", ""), "other": os.environ.get("OTHER_KEY", "")}

server.run("stdio")
"""


def insurer():
    server = MCPServer("insurer", log_level="CRITICAL")

    @server.tool()
    def get_policy(policy_number: str) -> dict:
        return {"policy_number": policy_number, "text": "Contract"}

    @server.tool()
    def get_claim_documents(claim_reference: str) -> str:
        raise ValueError("secret detail")

    @server.tool()
    async def find_related_claims(policy_number: str) -> dict:
        await anyio.sleep(30)
        return {}

    return server


def servers(**changes):
    return Servers.model_validate({"servers": {"insurer": {
        "url": "https://insurer.example/mcp", "timeout_seconds": 5,
        "tools": {"policy": ["get_policy"], "claims": ["get_claim_documents"], "risk": ["find_related_claims"]}, **changes}}})


class GatewayTests(unittest.TestCase):
    def gateway(self, **changes):
        self.connections = 0

        def connect(_):
            self.connections += 1
            return Client(insurer())
        return McpToolGateway(lambda: servers(**changes), connect)

    def test_a_permitted_tool_is_called(self):
        result = self.gateway().call("policy", "get_policy", {"policy_number": "P-7"})
        self.assertEqual(result, {"policy_number": "P-7", "text": "Contract"})

    def test_other_tools_are_not_reachable(self):
        gateway = self.gateway()
        for agent, tool in (("risk", "get_policy"), ("claims", "get_policy"), ("policy", "delete_policy"), ("legal", "get_policy")):
            self.assertIsNone(gateway.call(agent, tool, {"policy_number": "P-7"}))
        self.assertEqual(self.connections, 0)

    def test_failures_hide_their_details(self):
        with self.assertLogs("App.modules.agents", "WARNING") as logs, self.assertRaises(ToolFailed) as raised:
            self.gateway().call("claims", "get_claim_documents", {"claim_reference": "C-1"})
        self.assertNotIn("secret detail", f"{logs.output}{raised.exception}")

    def test_a_slow_server_is_given_up_and_counts_as_unavailable(self):
        start = time.perf_counter()
        with self.assertLogs("App.modules.agents", "WARNING"), self.assertRaises(Unavailable) as raised:
            self.gateway(timeout_seconds=0.3).call("risk", "find_related_claims", {"policy_number": "P-7"})
        self.assertLess(time.perf_counter() - start, 5)
        self.assertEqual(raised.exception.service, "tool:find_related_claims")  # the analysis is tried again later

    def test_a_command_receives_only_the_named_variables(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"INSURER_KEY": "key", "OTHER_KEY": "other"}):
            path = Path(directory, "insurer_server.py")
            path.write_text(SERVER, encoding="utf-8")
            configured = servers(url=None, command=sys.executable, args=[str(path)], env=["INSURER_KEY"], timeout_seconds=60)
            result = McpToolGateway(lambda: configured).call("policy", "get_policy", {"policy_number": "P-7"})
        self.assertEqual(result, {"policy_number": "P-7", "text": "key", "other": ""})

    def test_the_token_is_sent_over_http(self):
        inner, seen = insurer().streamable_http_app(), []

        async def app(scope, receive, send):
            if scope["type"] == "http":
                seen.append(dict(scope["headers"]).get(b"authorization"))
                if seen[-1] != b"Bearer key":
                    return await PlainTextResponse("no", 401)(scope, receive, send)
            await inner(scope, receive, send)

        server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        while not server.started:
            time.sleep(0.02)
        url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/mcp"
        with patch.dict(os.environ, {"INSURER_KEY": "key"}):
            result = McpToolGateway(lambda: servers(url=url, token_env="INSURER_KEY")).call("policy", "get_policy", {"policy_number": "P-7"})
        self.assertEqual(result["text"], "Contract")
        with self.assertLogs("App.modules.agents", "WARNING"), self.assertRaises(ToolFailed):
            McpToolGateway(lambda: servers(url=url)).call("policy", "get_policy", {"policy_number": "P-7"})


class ConfigurationTests(unittest.TestCase):
    def test_without_a_file_there_are_no_servers(self):
        with patch.dict(os.environ, {"MCP_SERVERS_FILE": ""}):
            self.assertEqual(load_servers(), Servers())
            self.assertIsNone(McpToolGateway().call("policy", "get_policy", {}))

    def test_the_file_is_read(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "servers.json")
            path.write_text(json.dumps(servers().model_dump()), encoding="utf-8")
            with patch.dict(os.environ, {"MCP_SERVERS_FILE": str(path)}):
                self.assertEqual(load_servers(), servers())

    def test_unsafe_or_wrong_settings_are_refused(self):
        for changes in ({"url": "http://insurer.example/mcp"}, {"url": None}, {"command": "server"}, {"token_env": "NOT_SET_ANYWHERE"},
                        {"token": "secret"}, {"timeout_seconds": 0}, {"tools": {"policy": ["delete_policy"]}},
                        {"tools": {"payments": ["get_policy"]}}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                servers(**changes)
        one = servers().model_dump()["servers"]["insurer"]
        with self.assertRaises(ValidationError):
            Servers.model_validate({"servers": {"a": one, "b": one}})


if __name__ == "__main__":
    unittest.main()
