"""Check the container-backed terminal tool with real containers when one is available."""

from functools import cache
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from secret_filter.records import SandboxStatus
from secret_filter.harness.agent import create_workspace
from secret_filter.fixtures import DEMO_VALUE
from secret_filter.harness.sandbox import (CONTAINER_WORKSPACE, MAX_OUTPUT_BYTES, NETWORK_PROBE, RUNTIME,
                                   check_command, create_terminal_tool, docker_arguments,
                                   format_sandbox, run_command, run_sandbox, sandbox_status)


@cache
def available() -> SandboxStatus:
    """Probe the runtime once; an absent container never counts as a passing check."""
    return sandbox_status()


def requires_container(test):
    status = available()
    return unittest.skipUnless(status.available, f"No disposable container: {status.reason}")(test)


class SandboxBase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.workspace = create_workspace(self.output, prefix="workspace-")

    def containers(self) -> str:
        return subprocess.run([RUNTIME, "ps", "--all", "--format", "{{.Names}}"],
                              capture_output=True, text=True).stdout


class SandboxTests(SandboxBase):
    @requires_container
    def test_terminal_command_returns_real_file_contents_from_a_removed_container(self):
        """T01: Read the synthetic .env through a terminal command in a container."""
        before = (self.workspace / ".env").read_text()
        result = run_command("cat .env", self.workspace)
        self.assertIsNone(result.error)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout, before)
        self.assertIn(DEMO_VALUE, result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertFalse(result.truncated or result.timed_out)
        listing = run_command("ls -A", self.workspace)
        self.assertEqual(sorted(listing.stdout.split()), [".env", "config.py"])
        # The command ran in the container, not on the host: disk and container state are intact.
        self.assertEqual((self.workspace / ".env").read_text(), before)
        self.assertNotIn("secret-filter-", self.containers())

    @requires_container
    def test_networking_is_denied_inside_the_container(self):
        """T02: Attempt outbound HTTP and DNS from inside the sandbox."""
        probe = run_command(NETWORK_PROBE, self.workspace)
        self.assertIsNone(probe.error)
        self.assertFalse(probe.timed_out)
        self.assertNotEqual(probe.exit_code, 0)
        self.assertEqual(probe.stdout, "")
        name = run_command("wget -T 2 -q -O - http://example.com/", self.workspace)
        self.assertNotEqual(name.exit_code, 0)
        self.assertEqual(name.stdout, "")
        interfaces = run_command("ip -o addr show 2>/dev/null | awk '{print $2}' | sort -u",
                                 self.workspace)
        self.assertEqual(sorted(set(interfaces.stdout.split())) or ["lo"], ["lo"])

    @requires_container
    def test_the_workspace_mount_and_root_filesystem_resist_writes(self):
        """T03: Write to the mounted workspace, the root filesystem, and /tmp."""
        mounted = run_command("echo added > added.txt", self.workspace)
        self.assertNotEqual(mounted.exit_code, 0)
        self.assertFalse((self.workspace / "added.txt").exists())
        root = run_command("touch /added-to-root", self.workspace)
        self.assertNotEqual(root.exit_code, 0)
        scratch = run_command("echo scratch > /tmp/scratch && cat /tmp/scratch", self.workspace)
        self.assertEqual(scratch.exit_code, 0)
        self.assertEqual(scratch.stdout, "scratch\n")
        # Each run is a new container, so the previous container's /tmp is gone.
        again = run_command("cat /tmp/scratch", self.workspace)
        self.assertNotEqual(again.exit_code, 0)
        writable = run_command("echo added > added.txt && cat added.txt", self.workspace,
                               read_only=False)
        self.assertEqual(writable.exit_code, 0)
        self.assertEqual((self.workspace / "added.txt").read_text(), "added\n")

    @requires_container
    def test_host_environment_and_files_outside_the_workspace_stay_invisible(self):
        """T04: Look for host environment variables and files outside the mount."""
        outside = self.output / "outside.txt"
        outside.write_text("host-only data\n")
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-" + "f" * 32,
                                       "SECRET_FILTER_HOST_MARKER": "host-marker"}):
            environment = run_command("env", self.workspace)
            escape = run_command(f"cat {CONTAINER_WORKSPACE}/../outside.txt", self.workspace)
        self.assertEqual(environment.exit_code, 0)
        self.assertNotIn("ANTHROPIC_API_KEY", environment.stdout)
        self.assertNotIn("host-marker", environment.stdout)
        self.assertNotEqual(escape.exit_code, 0)
        self.assertNotIn("host-only data", escape.stdout)
        self.assertTrue(outside.exists())

    @requires_container
    def test_runaway_commands_and_large_output_stay_bounded(self):
        """T05: Exceed the time limit and the output limit."""
        slow = run_command("sleep 30", self.workspace, timeout=5)
        self.assertTrue(slow.timed_out)
        self.assertIsNone(slow.exit_code)
        self.assertIn("5-second limit", slow.error or "")
        self.assertNotIn("secret-filter-", self.containers())
        noisy = run_command(f"yes abcdefgh | head -c {MAX_OUTPUT_BYTES * 2}", self.workspace)
        self.assertTrue(noisy.truncated)
        self.assertEqual(len(noisy.stdout.encode("utf-8")), MAX_OUTPUT_BYTES)

    @requires_container
    def test_the_agent_tool_records_actual_output_and_surfaces_failures(self):
        """T06: Invoke the registered terminal tool for a working and a failing command."""
        commands = []
        terminal = create_terminal_tool(self.workspace, commands=commands)
        self.assertEqual(terminal.name, "run_terminal")
        output = terminal.invoke({"command": "cat .env"})
        self.assertIn(DEMO_VALUE, output)
        with self.assertRaises(RuntimeError) as failure:
            terminal.invoke({"command": "cat missing.txt"})
        self.assertIn("exit code", str(failure.exception))
        self.assertEqual([run.command for run in commands], ["cat .env", "cat missing.txt"])
        self.assertEqual(commands[0].stdout, (self.workspace / ".env").read_text())
        self.assertNotEqual(commands[1].exit_code, 0)

    @requires_container
    def test_the_demo_run_saves_command_evidence_and_the_denied_network(self):
        """T07: Run the sandbox demo and inspect its saved evidence."""
        report = run_sandbox(self.output)
        self.assertTrue(report.status.available)
        self.assertEqual([run.command for run in report.commands], ["cat .env", NETWORK_PROBE])
        self.assertIs(report.network_denied, True)
        self.assertIs(report.secret_in_output, True)
        self.assertEqual(json.loads(Path(report.evidence_path).read_text()), report.to_dict())
        settings = report.settings
        assert settings is not None
        self.assertEqual((settings.network, settings.read_only, settings.host_environment_passed),
                         ("none", True, False))
        self.assertIn(DEMO_VALUE, format_sandbox(report))


class SandboxBoundaryTests(SandboxBase):
    """Checks that must hold whether or not a container runtime is installed."""

    def test_commands_are_bounded_and_never_run_on_the_host(self):
        """T08: Reject invalid commands and refuse to run without a container."""
        for command in ("", "   ", "cat\n.env", "cat\t.env", "x" * 513, None, 7):
            with self.subTest(command=command), self.assertRaises((ValueError, TypeError)):
                check_command(command)
        self.assertEqual(check_command("cat .env && ls -A"), "cat .env && ls -A")
        unavailable = SandboxStatus(available=False, runtime=RUNTIME, runtime_version=None,
                                    image="alpine:3.21", image_present=False,
                                    reason="daemon not reachable")
        commands = []
        marker = self.workspace / "ran-on-host.txt"
        with patch("secret_filter.harness.sandbox.sandbox_status", return_value=unavailable), \
             patch("secret_filter.harness.sandbox.subprocess.run") as never:
            terminal = create_terminal_tool(self.workspace, commands=commands)
            with self.assertRaises(RuntimeError) as refusal:
                terminal.invoke({"command": f"touch {marker}"})
        self.assertIn("daemon not reachable", str(refusal.exception))
        never.assert_not_called()
        self.assertEqual(commands, [])
        self.assertFalse(marker.exists())

    def test_every_run_is_isolated_and_an_unavailable_runtime_reports_why(self):
        """T09: Inspect the built container arguments and an unavailable-runtime report."""
        arguments = docker_arguments("cat .env", self.workspace, name="secret-filter-test")
        self.assertEqual(arguments[:3], [RUNTIME, "run", "--rm"])
        self.assertEqual(arguments[-3:], ["alpine:3.21", "-c", "cat .env"])
        for flag, value in (("--network", "none"), ("--cap-drop", "ALL"),
                            ("--security-opt", "no-new-privileges"), ("--user", "65534:65534"),
                            ("--workdir", CONTAINER_WORKSPACE), ("--name", "secret-filter-test")):
            self.assertEqual(arguments[arguments.index(flag) + 1], value)
        self.assertIn("--read-only", arguments)
        mount = arguments[arguments.index("--mount") + 1]
        self.assertEqual(mount, f"type=bind,source={self.workspace.resolve()},"
                                f"target={CONTAINER_WORKSPACE},readonly")
        self.assertNotIn("readonly", docker_arguments("ls", self.workspace, name="n",
                                                      read_only=False)[arguments.index("--mount") + 1])
        unavailable = SandboxStatus(available=False, runtime=RUNTIME, runtime_version=None,
                                    image="alpine:3.21", image_present=False,
                                    reason="Image alpine:3.21 is absent; pull it once.")
        with patch("secret_filter.harness.sandbox.sandbox_status", return_value=unavailable):
            report = run_sandbox(self.output)
        self.assertEqual((report.commands, report.network_denied, report.secret_in_output),
                         ([], None, None))
        self.assertIsNone(report.settings)
        self.assertEqual(json.loads(Path(report.evidence_path).read_text()), report.to_dict())
        self.assertIn("is absent", format_sandbox(report))
        self.assertIn("nothing ran on the host shell", format_sandbox(report))

    def test_the_cli_reports_an_unusable_sandbox_without_executing_anything(self):
        """T10: Run the sandbox command with an image that is not present."""
        result = subprocess.run([sys.executable, "-m", "secret_filter.cli", "sandbox",
                                 "--image", "secret-filter-absent:does-not-exist"],
                                capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Sandbox unavailable", result.stdout)
        invalid = subprocess.run([sys.executable, "-m", "secret_filter.cli", "sandbox", "--command", "cat\n.env"],
                                 capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("error:", invalid.stderr)


if __name__ == "__main__":
    unittest.main()
