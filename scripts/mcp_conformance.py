"""Checks the connection that the agents open to an MCP server against the conformance tests of the protocol.

    python scripts/mcp_conformance.py                          # every run listed in RUNS
    python scripts/mcp_conformance.py --scenario tools_call    # the runs of one scenario
    python scripts/mcp_conformance.py --report DIRECTORY       # keep what the tool recorded

It runs the tool @modelcontextprotocol/conformance with npx, in the version named in PACKAGE. For every run that tool
starts a test server on this computer and then starts this file again as the client, with the address of that server
as the last argument. The client connects with connect() of App/modules/agents/infrastructure/mcp/gateway.py, which
every tool call of the agents goes through, so the messages that are checked are the ones the application sends.

The application is a client of MCP servers and has no MCP server of its own, so the server tests of the tool do not
apply to it. Needs Node.js with npx, and has to be run with the Python environment of the application. The first run
downloads the tool from the npm registry. No server of an insurer, no model and no key is used.
"""

import argparse
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time


ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
PACKAGE = "@modelcontextprotocol/conformance@0.2.0"
# A scenario of the tool, the version of the protocol it is run at and the number of checks that have to pass. A tool
# call is checked with the handshake of the older versions and without one, as the version of 2026-07-28 works. The
# number is needed because the tool calls a run passed in which no check failed, also when the client sent nothing and
# no check ran at all.
#
# Client scenarios of the tool that are not run: the ones that need a client written for them, which calls certain
# tools in a certain order or sends back what it received (http-custom-headers, http-invalid-tool-headers,
# json-schema-2020-12-preservation, sep-2322-client-request-state), and the ones for what the application does not
# use (authorization flows, questions from the server to the user, resuming a stream, the skills extension).
RUNS = (("initialize", "2025-11-25", 1), ("tools_call", "2025-11-25", 2), ("tools_call", "2026-07-28", 2),
        ("request-metadata", "2026-07-28", 5), ("http-standard-headers", "2026-07-28", 3),
        ("json-schema-ref-no-deref", "2026-07-28", 1))
SCENARIOS = tuple(dict.fromkeys(scenario for scenario, _, _ in RUNS))
# The tool that the test server of a scenario offers to call. In the other scenarios the client asks for the list of
# tools, which the MCP library also does by itself after a tool call.
CALLS = {"tools_call": ("add_numbers", {"a": 2, "b": 3}), "http-standard-headers": ("test_headers", {})}
COLOURS = re.compile(r"\x1b\[[0-9;]*m")
COUNTS = re.compile(r"Passed: (\d+)/(\d+), (\d+) failed, (\d+) warnings")
# Signs that a shell does not read as part of a name. The tool hands the command of the client to sh or to cmd.exe.
# Letters of every alphabet are passed on as they are.
SHELL = re.compile(r"""[\s"'`$&|;<>()*?\[\]{}#!%^=,]""")
# The same for the command line of a batch file, which npx is on Windows, where an argument with a space is quoted.
BATCH = re.compile(r'[%^&|<>!"]')
# Seconds for a whole run of the tool, for the client as the tool limits it, and for the client as it limits itself.
# The client has to end first: on Windows the tool ends only the shell around a client that hangs and leaves the
# client itself behind.
SECONDS, TOOL_SECONDS, CLIENT_SECONDS = 300, 30, 20


class Failed(Exception):
    """The check cannot be run."""


async def exchange(url: str, scenario: str) -> None:
    """Open the connection of the application and send what the scenario looks at."""
    from App.modules.agents.infrastructure.mcp import gateway
    from App.modules.agents.infrastructure.mcp.servers import Server

    # The settings of a server accept plain http on this computer only, which is where the test server runs.
    async with gateway.connect(Server(url=url, tools={})) as client:
        if scenario in CALLS:
            tool, arguments = CALLS[scenario]
            result = await client.call_tool(tool, arguments)
            if result.is_error:
                raise Failed(f"the server answered {tool} with an error")
            print(f"{tool} answered:", " ".join(getattr(block, "text", "") for block in result.content))
        else:
            print("tools offered:", [tool.name for tool in (await client.list_tools()).tools])
        print("protocol version:", client.protocol_version)


def client(url: str, scenario: str) -> int:
    """The part the conformance tool starts with the address of its test server."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import anyio

    try:
        anyio.run(exchange, url, scenario)
    except Exception as exc:
        print(f"The client failed in the {scenario} scenario: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


def give_up() -> None:
    print(f"The client had no result after {CLIENT_SECONDS} seconds and ends itself.", file=sys.stderr, flush=True)
    os._exit(1)


def command() -> str:
    """What the tool starts as the client. It cuts this text at every space, adds the address of its server and hands
    the result to a shell."""
    python = sys.executable
    if SHELL.search(python) or python.startswith("~") or (not WINDOWS and "\\" in python):
        raise Failed(f"The path of this Python ({python}) has a space or a sign in it that a command line reads as "
                     "something else. The conformance tool starts the client through a shell, so use an environment "
                     "in a folder without spaces, brackets and signs such as & $ % ; ! in its name.")
    return f"{python} scripts/mcp_conformance.py --client"


def environment() -> dict[str, str]:
    """The environment of the tool and of the client it starts. The test server is on this computer, where a proxy
    would not find it."""
    local = "localhost,127.0.0.1,::1"
    theirs = os.environ.get("NO_PROXY") or os.environ.get("no_proxy")
    bypass = f"{theirs},{local}" if theirs else local
    # Windows does not tell the two spellings apart.
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
            **{name: bypass for name in (("NO_PROXY",) if WINDOWS else ("NO_PROXY", "no_proxy"))}}


def stop(process: subprocess.Popen) -> None:
    """End the tool with the server and the client it started. All of them hold its output open."""
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


@contextmanager
def interruptible():
    """Outside Windows, turn the signals that end this program into an exception. The tool runs in a group of its own
    and would be left running otherwise."""
    if WINDOWS or threading.current_thread() is not threading.main_thread():
        yield
        return

    def end(number, _):
        sys.exit(128 + number)

    before = {name: signal.signal(name, end) for name in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for name, handler in before.items():
            signal.signal(name, handler)


def execute(arguments: list[str]) -> tuple[int | None, str]:
    """Run the tool. Returns its exit code and what it printed, or no code when it gave no result in time."""
    # A group of its own, so that everything the tool started can be ended with it.
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
    process = subprocess.Popen(arguments, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", env=environment(), **group)
    deadline = time.monotonic() + SECONDS
    try:
        with interruptible():
            while time.monotonic() < deadline:
                # In short waits: on Windows a long one would not notice Ctrl+C before it is over.
                with suppress(subprocess.TimeoutExpired):
                    output = process.communicate(timeout=1)[0]
                    return process.returncode, output
            stop(process)
            try:
                return None, process.communicate(timeout=30)[0]
            except subprocess.TimeoutExpired as late:
                output = late.output or ""
                return None, output.decode("utf-8", "replace") if isinstance(output, bytes) else output
    except BaseException:
        stop(process)
        raise


def run(npx: str, scenario: str, version: str, expected: int, directory: Path) -> tuple[bool, str]:
    """One run of the tool. Returns whether the expected checks passed and what the tool printed."""
    code, output = execute([npx, "--yes", PACKAGE, "client", "--command", command(), "--scenario", scenario,
                            "--spec-version", version, "--timeout", str(TOOL_SECONDS * 1000),
                            "--output-dir", str(directory)])
    output = COLOURS.sub("", output).strip()
    if code is None:
        return False, f"{output}\nNo result after {SECONDS} seconds. The tool was stopped.".strip()
    counts = COUNTS.search(output)
    enough = bool(counts) and int(counts[1]) >= expected and counts[1] == counts[2]
    return code == 0 and "OVERALL: PASSED" in output and enough, output


def check(scenarios, directory: Path, verbose: bool = False) -> int:
    npx = shutil.which("npx")
    if not npx:
        raise Failed("npx was not found. Install Node.js, which the conformance tool runs on.")
    if WINDOWS and BATCH.search(str(directory)):
        raise Failed(f"The folder for the records of the tool ({directory}) has a sign in its name that the command "
                     "line of Windows reads as something else. Name a folder without % ^ & ! with --report.")
    runs = [planned for planned in RUNS if planned[0] in scenarios]
    # The tool prints symbols that the console of Windows cannot show in every encoding.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    print(f"{PACKAGE} against connect() of App/modules/agents/infrastructure/mcp/gateway.py")
    failed = 0
    for scenario, version, expected in runs:
        passed, output = run(npx, scenario, version, expected, directory)
        counts = COUNTS.search(output)
        checks = f"{counts[1]} of {counts[2]} checks passed, {expected} expected" if counts else "no result"
        print(f"  {'passed' if passed else 'FAILED'}  {scenario} at {version}: {checks}", flush=True)
        if verbose or not passed:
            print("\n".join(f"      {line}" for line in output.splitlines()), flush=True)
        failed += not passed
    print(f"{len(runs) - failed} of {len(runs)} runs passed.")
    return 1 if failed else 0


def main(arguments=None) -> int:
    parser = argparse.ArgumentParser(description="Checks the MCP connection of the agents with the conformance tool.")
    parser.add_argument("--scenario", action="append", choices=SCENARIOS, help="only this scenario; may be given more than once")
    parser.add_argument("--report", type=Path, help="folder that keeps what the tool recorded; without it nothing is kept")
    parser.add_argument("--verbose", action="store_true", help="print what the tool printed, also for runs that passed")
    parser.add_argument("--client", action="store_true", help="used by the conformance tool: be the client of the server at URL")
    parser.add_argument("url", nargs="?", help="with --client, the address of the test server")
    options = parser.parse_args(arguments)
    if options.client:
        if not options.url:
            parser.error("--client needs the address of the test server")
        limit = threading.Timer(CLIENT_SECONDS, give_up)
        limit.daemon = True
        limit.start()
        try:
            return client(options.url, os.environ.get("MCP_CONFORMANCE_SCENARIO", ""))
        finally:
            limit.cancel()
    if options.url:
        parser.error("an address is only used together with --client")
    try:
        if options.report:
            options.report.mkdir(parents=True, exist_ok=True)
            return check(options.scenario or SCENARIOS, options.report.resolve(), options.verbose)
        with tempfile.TemporaryDirectory() as directory:
            return check(options.scenario or SCENARIOS, Path(directory), options.verbose)
    except Failed as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
