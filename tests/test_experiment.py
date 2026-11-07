"""Check the connected agent loop against the local scripted model."""

import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from secret_filter.experiment import DEMO_FILES, create_workspace, run_agent
from secret_filter.mock_server import FINAL_REPLY, MockServer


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
