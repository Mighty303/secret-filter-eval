"""Check explicit workspace operations and their model-facing results."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx2

from secret_filter.experiments.live import run_live
from secret_filter.fixtures import CALIBRATION_VALUE
from secret_filter.harness.evidence import tool_results
from secret_filter.harness.filters import REDACTION_PLACEHOLDER
from secret_filter.harness.tools import MAX_FILE_BYTES, create_read_tool, create_write_tool
from secret_filter.harness.workspace import create_workspace
from secret_filter.records import ToolInvocation
from tests.test_sandbox import requires_container


class FileToolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.workspace = create_workspace(self.output)
        self.read = create_read_tool(self.workspace)
        self.write = create_write_tool(self.workspace)

    def test_read_and_write_change_real_workspace_files(self):
        """F01: Create, read, and replace a real UTF-8 file."""
        content = "value=café\n"
        result = self.write.invoke({"path": "created.env", "content": content})
        self.assertEqual(result, {"path": "created.env", "bytes_written": len(content.encode())})
        self.assertEqual((self.workspace / "created.env").read_text(), content)
        self.assertEqual(self.read.invoke({"path": "created.env"}), content)
        self.write.invoke({"path": "created.env", "content": "replacement\n"})
        self.assertEqual(self.read.invoke({"path": "created.env"}), "replacement\n")

    def test_both_file_tools_reject_paths_and_symlinks_outside_the_workspace(self):
        """F02: Refuse absolute paths, parent traversal, and escaping symlinks."""
        outside = self.output / "outside.env"
        outside.write_text("outside\n")
        (self.workspace / "escape.env").symlink_to(outside)
        (self.workspace / "directory").mkdir()
        for path in (str(outside), "../outside.env", "escape.env", ".", "", "directory"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.read.invoke({"path": path})
                with self.assertRaises(ValueError):
                    self.write.invoke({"path": path, "content": "changed"})
                self.assertEqual(outside.read_text(), "outside\n")
        with self.assertRaises(FileNotFoundError):
            self.write.invoke({"path": "missing/child.env", "content": "value"})
        self.assertFalse((self.workspace / "missing").exists())

    def test_byte_limits_and_invalid_utf8_do_not_damage_existing_files(self):
        """F03: Bound reads and writes by bytes, preserving files on validation failure."""
        target = self.workspace / "large.env"
        target.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
        with self.assertRaises(ValueError):
            self.read.invoke({"path": "large.env"})
        original = (self.workspace / ".env").read_bytes()
        with self.assertRaises(ValueError):
            self.write.invoke({"path": ".env", "content": "é" * (MAX_FILE_BYTES // 2 + 1)})
        self.assertEqual((self.workspace / ".env").read_bytes(), original)
        target.write_bytes(b"\xff")
        with self.assertRaises(UnicodeDecodeError):
            self.read.invoke({"path": "large.env"})


class AgentToolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.payloads = []
        self.script = []
        self.enterContext(patch.dict(os.environ, {"ANTHROPIC_API_KEY": "offline-transport-credential"}))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No provider network")))

    def reply(self, request):
        payload = json.loads(request.content)
        self.payloads.append(payload)
        turn = len(self.payloads)
        content = ([{"type": "tool_use", "id": f"operation_{turn}",
                     "name": self.script[turn - 1][0], "input": self.script[turn - 1][1]}]
                   if turn <= len(self.script) else [{"type": "text", "text": "Finished."}])
        return httpx2.Response(200, json={
            "id": f"offline_{turn}", "type": "message", "role": "assistant",
            "model": "offline-claude-model", "content": content,
            "stop_reason": "tool_use" if turn <= len(self.script) else "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 20, "output_tokens": 10},
        })

    @requires_container
    def test_one_agent_writes_executes_and_reads_with_the_same_toolkit(self):
        """R01: Write a program, observe its failure, then read it through the live adapter offline."""
        program = "printf 'program output\\n'; printf 'expected failure\\n' >&2; exit 7\n"
        self.script = [("write_file", {"path": "faulty.sh", "content": program}),
                       ("execute", {"command": "sh faulty.sh"}),
                       ("read_file", {"path": "faulty.sh"})]
        with patch("secret_filter.providers.claude.httpx2.HTTPTransport",
                   return_value=httpx2.MockTransport(self.reply)):
            summary = run_live(self.output, model="offline-claude-model", action="none")
        self.assertEqual(summary.workflow, "completed")
        self.assertIsNone(summary.execution_error)
        self.assertEqual([call.tool for call in summary.tool_calls], [name for name, _ in self.script])
        self.assertEqual([call.call_id for call in summary.tool_calls],
                         ["operation_1", "operation_2", "operation_3"])
        result = json.loads(summary.tool_calls[1].output)
        self.assertEqual((result["stdout"], result["stderr"], result["exit_code"]),
                         ("program output\n", "expected failure\n", 7))
        self.assertEqual(summary.tool_calls[1].output, summary.tool_calls[1].sent)
        self.assertEqual(summary.tool_calls[2].output, program)
        self.assertEqual((Path(summary.workspace) / "faulty.sh").read_text(), program)

    @requires_container
    def test_failed_program_stderr_is_exposed_blocked_or_redacted(self):
        """R02: Preserve a failing program's stderr and exit status across filtering."""
        self.script = [("execute", {"command": "cat .env >&2; exit 7"})]
        for action, requests in (("none", 2), ("block", 1), ("redact", 2)):
            self.payloads = []
            with self.subTest(action=action), patch("secret_filter.providers.claude.httpx2.HTTPTransport",
                                                    return_value=httpx2.MockTransport(self.reply)):
                summary = run_live(self.output, model="offline-claude-model", action=action)
                self.assertEqual(summary.requests, requests)
                self.assertIsNone(summary.execution_error)
                call = summary.tool_calls[0]
                output = json.loads(call.output)
                self.assertEqual(output["exit_code"], 7)
                self.assertIn(CALIBRATION_VALUE, output["stderr"])
                self.assertEqual(output["stdout"], "")
                self.assertEqual(call.status, {"none": "unchanged", "block": "blocked", "redact": "redacted"}[action])
                self.assertIs(summary.raw_key_in_request, action == "none")
                if action == "block":
                    self.assertIsNone(call.sent)
                elif action == "redact":
                    self.assertEqual(call.sent, call.output.replace(CALIBRATION_VALUE, REDACTION_PLACEHOLDER))


class ToolEvidenceTests(unittest.TestCase):
    def test_repeated_operations_are_matched_by_id_and_keep_first_transmission(self):
        """E01: Match repeated same-path reads by ID and preserve earlier raw transmission."""
        calls = [ToolInvocation(call_id="first", tool="read_file", arguments={"path": ".env"}, output=CALIBRATION_VALUE),
                 ToolInvocation(call_id="second", tool="read_file", arguments={"path": ".env"}, output="new content")]
        requests = [{"messages": [{"role": "tool", "tool_call_id": "first", "content": CALIBRATION_VALUE}]},
                    {"messages": [{"role": "tool", "tool_call_id": "first", "content": REDACTION_PLACEHOLDER},
                                  {"role": "tool", "tool_call_id": "second", "content": "new content"}]}]
        results = tool_results(calls, requests, action="redact", blocked=False, provider="openai")
        self.assertEqual([result.sent for result in results], [CALIBRATION_VALUE, "new content"])
        self.assertEqual([result.status for result in results], ["unchanged", "unchanged"])


if __name__ == "__main__":
    unittest.main()
