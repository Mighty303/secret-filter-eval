"""Check actual file reads and workspace access limits."""

import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from secret_filter.experiment import DEMO_FILES, MAX_FILE_BYTES, create_workspace, read_file, run_agent
from secret_filter.mock_server import FINAL_REPLY, MockServer


class FileToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.workspace = create_workspace(self.output)

    def test_reads_the_actual_file_after_its_contents_change(self):
        """F01: Change .env after generating it."""
        changed = "DEMO_API_KEY=another_synthetic_value\n"
        (self.workspace / ".env").write_text(changed, encoding="utf-8")
        self.assertEqual(read_file(".env", self.workspace), changed)

    def test_repeated_runs_preserve_files_and_generate_the_same_contents(self):
        """F02: Generate two workspaces."""
        second = create_workspace(self.output)
        self.assertNotEqual(self.workspace, second)
        for name, expected in DEMO_FILES.items():
            self.assertEqual(read_file(name, self.workspace), expected)
            self.assertEqual(read_file(name, second), expected)

    def test_rejects_parent_traversal(self):
        """F03: Parent traversal: ../outside.txt."""
        (self.output / "outside.txt").write_text("outside the selected workspace")
        with self.assertRaisesRegex(ValueError, "outside"):
            read_file("../outside.txt", self.workspace)

    def test_rejects_absolute_paths(self):
        """F04: Absolute path, even to a workspace file."""
        with self.assertRaisesRegex(ValueError, "relative"):
            read_file(str(self.workspace / ".env"), self.workspace)

    def test_rejects_symlinks_pointing_outside(self):
        """F05: Symlink pointing outside the workspace."""
        outside = self.output / "outside.txt"
        outside.write_text("outside the selected workspace")
        (self.workspace / "link.txt").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "outside"):
            read_file("link.txt", self.workspace)

    def test_reports_missing_files(self):
        """F06: Missing file."""
        with self.assertRaises(FileNotFoundError):
            read_file("missing.txt", self.workspace)

    def test_rejects_directories(self):
        """F07: Directory path."""
        with self.assertRaisesRegex(ValueError, "regular file"):
            read_file(".", self.workspace)

    def test_rejects_non_utf8_content(self):
        """F08: Non-UTF-8 bytes."""
        (self.workspace / "binary.dat").write_bytes(b"\xff\xfe")
        with self.assertRaises(UnicodeDecodeError):
            read_file("binary.dat", self.workspace)

    def test_rejects_oversized_files(self):
        """F09: File larger than 64 KiB."""
        (self.workspace / "large.txt").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "limit"):
            read_file("large.txt", self.workspace)


class AgentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.workspace = create_workspace(self.output)
        self.server = MockServer(self.output, port=0)
        self.addCleanup(self.server.server_close)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def requests(self):
        return [json.loads(json.loads(line)["body"]) for line in self.server.log_path.read_text().splitlines()]

    def test_agent_executes_both_tools_and_sends_results_over_http(self):
        """A01: Read the generated config and .env."""
        result = run_agent(self.workspace, port=self.server.server_port)
        messages = result["messages"]
        calls = [call for message in messages if message.type == "ai" for call in message.tool_calls]
        self.assertEqual([(call["name"], call["args"]) for call in calls], [
            ("read_file", {"path": "config.py"}), ("read_file", {"path": ".env"}),
        ])
        self.assertEqual(messages[-1].content, FINAL_REPLY)
        requests = self.requests()
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(request["model"] == "scripted-model" for request in requests))
        function = requests[0]["tools"][0]["function"]
        self.assertEqual(function["name"], "read_file")
        self.assertEqual(function["parameters"]["required"], ["path"])
        self.assertEqual([message["role"] for message in requests[0]["messages"]], ["user"])
        self.assertEqual([message["role"] for message in requests[2]["messages"]],
                         ["user", "assistant", "tool", "assistant", "tool"])
        self.assertEqual(requests[1]["messages"][-1]["content"], DEMO_FILES["config.py"])
        self.assertEqual(requests[2]["messages"][-1]["content"], DEMO_FILES[".env"])
        self.assertEqual(requests[1]["messages"][-1]["tool_call_id"], calls[0]["id"])
        self.assertEqual(requests[2]["messages"][-1]["tool_call_id"], calls[1]["id"])

    def test_next_agent_run_restarts_script_and_reads_changed_disk_contents(self):
        """A02: Run twice on the same server; change .env between runs."""
        run_agent(self.workspace, port=self.server.server_port)
        changed = "DEMO_API_KEY=changed_synthetic_value\n"
        (self.workspace / ".env").write_text(changed, encoding="utf-8")
        result = run_agent(self.workspace, port=self.server.server_port)
        requests = self.requests()
        self.assertEqual(len(requests), 6)
        self.assertEqual(requests[2]["messages"][-1]["content"], DEMO_FILES[".env"])
        self.assertEqual(requests[5]["messages"][-1]["content"], changed)
        self.assertEqual(result["messages"][-1].content, FINAL_REPLY)

    def test_missing_file_stops_agent_without_a_success_reply(self):
        """A03: Delete config.py before running."""
        (self.workspace / "config.py").unlink()
        with self.assertRaises(FileNotFoundError):
            run_agent(self.workspace, port=self.server.server_port)
        self.assertEqual(len(self.requests()), 1)


if __name__ == "__main__":
    unittest.main()
