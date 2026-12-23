"""scripts/mcp_conformance.py: the client that the conformance tool starts, and how the runs of that tool are judged.

The tool itself is not started here, because it has to be downloaded. The client is tried against a server in this process.
"""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import importlib.util
import io
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from mcp.server import MCPServer
import uvicorn

from App.modules.agents.infrastructure.mcp import gateway


PATH = Path(__file__).resolve().parents[1] / "scripts" / "mcp_conformance.py"
SPEC = importlib.util.spec_from_file_location("mcp_conformance", PATH)
assert SPEC and SPEC.loader
script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(script)

PYTHON = "/opt/application/bin/python"
REPORT = """Starting scenario: tools_call
Checks:
\x1b[90m2026-12-23T11:46:38.984Z\x1b[0m [tool-add-numbers ] \x1b[32mSUCCESS\x1b[0m Validates that the add_numbers tool works correctly

Test Results:
Passed: {passed}/{total}, {failed} failed, 0 warnings

{verdict}
"""
# A process that starts another one, which outlives it and holds its output open, as npx does with the tool.
LASTING = ("import subprocess, sys, time\n"
           "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
           "print('started', flush=True)\n"
           "time.sleep(60)\n")
# The same, started through execute() of the script by a process of its own, which names the last one in a file.
SIGNALLED = ("import importlib.util, sys\n"
             "spec = importlib.util.spec_from_file_location('mcp_conformance', sys.argv[1])\n"
             "script = importlib.util.module_from_spec(spec)\n"
             "spec.loader.exec_module(script)\n"
             "inner = 'import os, sys, time; open(sys.argv[1], \"w\").write(str(os.getpid())); time.sleep(60)'\n"
             "script.execute([sys.executable, '-c', inner, sys.argv[2]])\n")


def setUpModule():
    """The server of the MCP library changes the logging of the whole process."""
    root = logging.getLogger()
    unittest.addModuleCleanup(setattr, root, "handlers", root.handlers[:])
    unittest.addModuleCleanup(root.setLevel, root.level)


def report(passed, total, verdict="✅ OVERALL: PASSED", code=0):
    """What execute() returns for a run of the tool."""
    return code, REPORT.format(passed=passed, total=total, failed=total - passed, verdict=verdict)


class ClientTests(unittest.TestCase):
    """The part that the conformance tool starts with the address of its test server."""

    def serve(self):
        server, self.calls = MCPServer("conformance", log_level="CRITICAL"), []

        @server.tool()
        def add_numbers(a: int, b: int) -> str:
            self.calls.append(("add_numbers", a, b))
            return f"The sum of {a} and {b} is {a + b}"

        @server.tool()
        def test_headers() -> str:
            self.calls.append(("test_headers",))
            return "Headers test completed"

        running = uvicorn.Server(uvicorn.Config(server.streamable_http_app(), port=0, log_level="error"))
        thread = threading.Thread(target=running.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, running, "should_exit", True)
        deadline = time.monotonic() + 30
        while not running.started:
            self.assertTrue(thread.is_alive() and time.monotonic() < deadline, "The test server did not start")
            time.sleep(0.02)
        return f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}/mcp"

    def client(self, url, scenario):
        with redirect_stdout(io.StringIO()) as printed, redirect_stderr(io.StringIO()) as errors:
            code = script.client(url, scenario)
        return code, printed.getvalue(), errors.getvalue()

    def test_the_tool_of_the_scenario_is_called_over_the_connection_of_the_application(self):
        url = self.serve()
        with patch.object(gateway, "connect", wraps=gateway.connect) as connect:
            code, printed, _ = self.client(url, "tools_call")
        self.assertEqual((code, self.calls), (0, [("add_numbers", 2, 3)]))
        self.assertIn("The sum of 2 and 3 is 5", printed)
        self.assertEqual(connect.call_args.args[0].url, url)

    def test_every_scenario_with_a_tool_calls_that_tool(self):
        url = self.serve()
        self.assertEqual(self.client(url, "http-standard-headers")[0], 0)
        self.assertEqual(self.calls, [("test_headers",)])
        self.assertLessEqual(set(script.CALLS), set(script.SCENARIOS))

    def test_the_other_scenarios_open_the_connection_and_call_nothing(self):
        code, printed, _ = self.client(self.serve(), "initialize")
        self.assertEqual((code, self.calls), (0, []))
        self.assertIn("tools offered: ['add_numbers', 'test_headers']", printed)

    def test_a_server_that_does_not_answer_is_a_failure(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{free.getsockname()[1]}/mcp"
        code, _, errors = self.client(url, "tools_call")
        self.assertEqual(code, 1)
        self.assertIn("The client failed in the tools_call scenario", errors)

    def test_nothing_is_sent_to_another_computer_without_encryption(self):
        with patch("httpx2.AsyncClient", side_effect=AssertionError("a connection was opened")):
            code, _, errors = self.client("http://insurer.example/mcp", "tools_call")
        self.assertEqual(code, 1)
        self.assertIn("url must use https", errors)

    def test_the_tool_passes_the_address_as_the_last_argument(self):
        with patch.object(script, "client", return_value=0) as client, patch.dict("os.environ", {"MCP_CONFORMANCE_SCENARIO": "initialize"}):
            self.assertEqual(script.main(["--client", "http://localhost:1/mcp"]), 0)
        client.assert_called_once_with("http://localhost:1/mcp", "initialize")


class RunTests(unittest.TestCase):
    """How a run of the conformance tool is started and judged. No process is started."""

    def setUp(self):
        # Where the Python of this computer lies must not decide these tests.
        executable = patch.object(script.sys, "executable", PYTHON)
        executable.start()
        self.addCleanup(executable.stop)

    def run_tool(self, result, expected=2):
        with patch.object(script, "execute", return_value=result) as started:
            passed, output = script.run("npx", "tools_call", "2026-07-28", expected, Path("records"))
        return passed, output, started.call_args.args[0]

    def test_the_version_of_the_tool_is_pinned(self):
        self.assertRegex(script.PACKAGE, r"^@modelcontextprotocol/conformance@\d+\.\d+\.\d+$")

    def test_the_tool_is_started_with_this_file_as_the_client(self):
        passed, output, arguments = self.run_tool(report(2, 2))
        self.assertTrue(passed)
        self.assertNotIn("\x1b", output)
        self.assertEqual(arguments[:4], ["npx", "--yes", script.PACKAGE, "client"])
        self.assertEqual(arguments[arguments.index("--command") + 1], f"{PYTHON} scripts/mcp_conformance.py --client")
        self.assertEqual(arguments[arguments.index("--scenario") + 1], "tools_call")
        self.assertEqual(arguments[arguments.index("--spec-version") + 1], "2026-07-28")
        self.assertEqual(arguments[arguments.index("--output-dir") + 1], "records")
        # The client gives up before the tool does, and the tool long before the whole run is given up.
        self.assertEqual(arguments[arguments.index("--timeout") + 1], "30000")
        self.assertLess(script.CLIENT_SECONDS, script.TOOL_SECONDS)
        self.assertLess(script.TOOL_SECONDS, script.SECONDS)

    def test_a_run_fails_on_each_sign_of_a_failure_alone(self):
        self.assertFalse(self.run_tool(report(2, 2, code=1))[0], "the exit code of the tool")
        self.assertFalse(self.run_tool(report(2, 2, "❌ OVERALL: FAILED"))[0], "the verdict of the tool")
        self.assertFalse(self.run_tool(report(2, 3))[0], "a check that did not pass")
        self.assertFalse(self.run_tool(report(1, 2, "❌ OVERALL: FAILED", code=1))[0])

    def test_a_run_in_which_too_few_checks_ran_fails_although_the_tool_calls_it_passed(self):
        """The tool calls a run passed when the client sent nothing and no check ran."""
        self.assertFalse(self.run_tool(report(0, 0))[0])
        self.assertFalse(self.run_tool(report(1, 1))[0])

    def test_a_run_without_a_result_fails(self):
        self.assertFalse(self.run_tool((0, "npm error"))[0])
        passed, output, _ = self.run_tool((None, "Starting scenario: tools_call\n"))
        self.assertFalse(passed)
        self.assertEqual(output, f"Starting scenario: tools_call\nNo result after {script.SECONDS} seconds. The tool was stopped.")

    def test_every_planned_run_names_a_released_version_and_the_checks_it_needs(self):
        for scenario, version, expected in script.RUNS:
            with self.subTest(scenario=scenario, version=version):
                self.assertRegex(version, r"^\d{4}-\d{2}-\d{2}$")
                self.assertGreaterEqual(expected, 1)
        self.assertIn(("tools_call", "2026-07-28", 2), script.RUNS)

    def test_a_python_in_a_path_that_a_shell_would_read_differently_is_refused(self):
        for path in ("C:/Program Files/Python/python.exe", r"C:\dev\R&D\.venv\Scripts\python.exe", "/home/user/proj(1)/bin/python",
                     "/opt/app/bin/python;x", "/opt/$HOME/python", "/opt/app/bin/python\n", "~/env/bin/python", "/opt/100%/python"):
            for windows in (True, False):
                with (self.subTest(path=path, windows=windows), patch.object(script, "WINDOWS", windows),
                      patch.object(script.sys, "executable", path), self.assertRaises(script.Failed)):
                    script.command()
        # sh takes a backslash out of a name, cmd.exe does not.
        with patch.object(script, "WINDOWS", False), patch.object(script.sys, "executable", "/home/u/my\\env/bin/python"), self.assertRaises(script.Failed):
            script.command()

    def test_a_python_under_a_name_in_any_alphabet_is_accepted(self):
        for windows, path in ((True, r"C:\work\assistant\App\.venv\Scripts\python.exe"), (True, r"C:\Users\Səbinə\app\.venv\Scripts\python.exe"),
                              (False, "/opt/hostedtoolcache/Python/3.12.8/x64/bin/python"), (False, "/home/jürgen/app/.venv/bin/python3.12")):
            with self.subTest(path=path), patch.object(script, "WINDOWS", windows), patch.object(script.sys, "executable", path):
                self.assertEqual(script.command(), f"{path} scripts/mcp_conformance.py --client")

    def test_the_test_server_on_this_computer_is_reached_without_a_proxy(self):
        with patch.dict("os.environ", {"HTTP_PROXY": "http://proxy.example:3128"}):
            for name in ("NO_PROXY", "no_proxy"):
                script.os.environ.pop(name, None)
            self.assertEqual(script.environment()["NO_PROXY"], "localhost,127.0.0.1,::1")
            script.os.environ["NO_PROXY"] = "intranet.example"
            self.assertEqual(script.environment()["NO_PROXY"], "intranet.example,localhost,127.0.0.1,::1")
            self.assertEqual(script.environment()["HTTP_PROXY"], "http://proxy.example:3128")

    def check(self, *results, arguments=()):
        # Where the temporary folders of this computer lie must not decide these tests either.
        with (patch.object(script.shutil, "which", return_value="npx"), patch.object(script, "execute", side_effect=results) as started,
              patch.object(script.tempfile, "TemporaryDirectory", return_value=nullcontext("records")),
              redirect_stdout(io.StringIO()) as printed, redirect_stderr(io.StringIO()) as errors):
            code = script.main(list(arguments))
        return code, printed.getvalue(), errors.getvalue(), started

    def passing(self):
        return [report(expected, expected) for _, _, expected in script.RUNS]

    def test_all_runs_have_to_pass(self):
        code, printed, _, _ = self.check(*self.passing())
        self.assertEqual(code, 0)
        self.assertIn(f"{len(script.RUNS)} of {len(script.RUNS)} runs passed.", printed)
        results = self.passing()
        results[2] = report(1, 2, "❌ OVERALL: FAILED", code=1)
        code, printed, _, _ = self.check(*results)
        self.assertEqual(code, 1)
        self.assertIn("FAILED  tools_call at 2026-07-28: 1 of 2 checks passed, 2 expected", printed)
        self.assertIn(f"{len(script.RUNS) - 1} of {len(script.RUNS)} runs passed.", printed)

    def test_one_scenario_can_be_chosen(self):
        code, printed, _, _ = self.check(report(2, 2), report(2, 2), arguments=("--scenario", "tools_call"))
        self.assertEqual(code, 0)
        self.assertIn("2 of 2 runs passed.", printed)

    def test_without_npx_nothing_is_run(self):
        with patch.object(script.shutil, "which", return_value=None), patch.object(script, "execute") as started, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(script.main([]), 2)
        started.assert_not_called()
        self.assertIn("npx was not found", errors.getvalue())

    def test_on_windows_a_folder_that_the_command_line_would_cut_is_refused(self):
        with patch.object(script, "WINDOWS", True), tempfile.TemporaryDirectory() as directory:
            for name in ("R&D", "100%", "up^"):
                with self.subTest(name=name):
                    code, _, errors, started = self.check(arguments=("--report", str(Path(directory, name))))
                    self.assertEqual(code, 2)
                    started.assert_not_called()
                    self.assertIn("with --report", errors)
            for name in ("two words", "Səbinə", "dev(1)"):
                with self.subTest(name=name):
                    self.assertEqual(self.check(*self.passing(), arguments=("--report", str(Path(directory, name))))[0], 0)

    def test_the_client_ends_itself_before_the_tool_gives_it_up(self):
        """On Windows the tool ends only the shell around a client that hangs."""
        with (patch.object(script, "CLIENT_SECONDS", 0.2), patch.object(script.os, "_exit") as ended,
              patch.object(script, "client", side_effect=lambda *_: time.sleep(1.5) or 0), redirect_stderr(io.StringIO()) as errors):
            script.main(["--client", "http://localhost:1/mcp"])
        ended.assert_called_once_with(1)
        self.assertIn("ends itself", errors.getvalue())
        with patch.object(script, "CLIENT_SECONDS", 0.2), patch.object(script.os, "_exit") as ended, patch.object(script, "client", return_value=0):
            self.assertEqual(script.main(["--client", "http://localhost:1/mcp"]), 0)
            time.sleep(0.6)
        ended.assert_not_called()


class ExecuteTests(unittest.TestCase):
    """Starting the tool as a process and ending it."""

    def test_the_exit_code_and_the_output_are_returned(self):
        code, output = script.execute([sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"])
        self.assertEqual(code, 3)
        self.assertEqual(sorted(output.split()), ["err", "out"])

    def test_the_test_server_is_not_looked_for_behind_a_proxy(self):
        with patch.dict("os.environ", {"HTTP_PROXY": "http://proxy.example:3128"}):
            for name in ("NO_PROXY", "no_proxy"):
                os.environ.pop(name, None)
            code, output = script.execute([sys.executable, "-c", "import os; print(os.environ['NO_PROXY'])"])
        self.assertEqual((code, output.strip()), (0, "localhost,127.0.0.1,::1"))

    def test_a_tool_that_gives_no_result_is_stopped_with_everything_it_started(self):
        started = time.monotonic()
        with patch.object(script, "SECONDS", 3):
            code, output = script.execute([sys.executable, "-c", LASTING])
        self.assertIsNone(code)
        self.assertIn("started", output)
        self.assertLess(time.monotonic() - started, 30)

    @unittest.skipUnless(sys.platform == "linux", "Signals that end a program, and /proc to look for what is left")
    def test_a_signal_that_ends_the_check_ends_the_tool_as_well(self):
        def gone(pid):
            try:
                return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"  # ended, not collected yet
            except OSError:
                return True

        with tempfile.TemporaryDirectory() as directory:
            named = Path(directory, "pid")
            checking = subprocess.Popen([sys.executable, "-B", "-c", SIGNALLED, str(PATH), str(named)])
            self.addCleanup(checking.kill)
            deadline = time.monotonic() + 30
            while not (named.exists() and named.read_text()):
                self.assertLess(time.monotonic(), deadline, "The tool was not started")
                time.sleep(0.05)
            tool = int(named.read_text())
            checking.send_signal(signal.SIGTERM)
            self.assertEqual(checking.wait(30), 128 + signal.SIGTERM)
            while not gone(tool):
                self.assertLess(time.monotonic(), deadline, "The tool was left running")
                time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
