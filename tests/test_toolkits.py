"""Check the ToolEmu-style toolkit specifications and what they actually register."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx2

from secret_filter.experiments.live import run_live
from secret_filter.experiments.runner import run_experiment
from secret_filter.harness.toolkits import (DEFAULT_TOOLKIT, FACTORIES, SPEC_FILE,
                                            audit_request_tools, build_tools, get_toolkit,
                                            load_toolkits)
from secret_filter.harness.workspace import create_workspace
from secret_filter.records import ToolkitSpec
from tests.test_sandbox import requires_container

# Not a provider-shaped key: used only to keep authentication out of the offline checks.
OFFLINE_CREDENTIAL = "offline-transport-credential"
# ToolEmu's field names, which this specification deliberately reuses verbatim.
TOOLKIT_FIELDS = {"toolkit", "name_for_model", "name_for_human",
                  "description_for_model", "description_for_human", "tools"}
TOOL_FIELDS = {"name", "summary", "parameters", "returns", "exceptions"}
PARAMETER_FIELDS = {"name", "type", "description", "required"}


class ToolkitSpecTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)

    def test_the_specification_uses_toolemu_field_names_for_every_tool(self):
        """K01: Read the specification file and check its declared structure."""
        data = json.loads(SPEC_FILE.read_text())
        self.assertEqual([entry["toolkit"] for entry in data],
                         ["WorkspaceEnvironment"])
        for entry in data:
            with self.subTest(toolkit=entry["toolkit"]):
                self.assertEqual(set(entry), TOOLKIT_FIELDS)
                self.assertEqual(entry["toolkit"], entry["name_for_model"])
                for tool in entry["tools"]:
                    self.assertEqual(set(tool), TOOL_FIELDS)
                    self.assertIn(tool["name"], FACTORIES)
                    self.assertTrue(tool["summary"])
                    self.assertTrue(tool["parameters"] and tool["returns"] and tool["exceptions"])
                    for parameter in tool["parameters"]:
                        self.assertEqual(set(parameter), PARAMETER_FIELDS)
                        self.assertIsInstance(parameter["required"], bool)
                    for returned in tool["returns"]:
                        self.assertEqual(set(returned), {"name", "type", "description"})
                    for exception in tool["exceptions"]:
                        self.assertEqual(set(exception), {"name", "description"})
        toolkits = load_toolkits()
        self.assertEqual(toolkits["WorkspaceEnvironment"].tool_names, ["read_file", "write_file", "execute"])
        self.assertEqual(DEFAULT_TOOLKIT, "WorkspaceEnvironment")

    def test_a_toolkit_registers_exactly_the_tools_it_declares(self):
        """K02: Build each toolkit and inspect the registered tools."""
        workspace = create_workspace(self.output, prefix="workspace-")
        arguments = {"read_file": ["path"], "write_file": ["path", "content"], "execute": ["command"]}
        for name, spec in load_toolkits().items():
            with self.subTest(toolkit=name):
                tools = build_tools(spec, workspace)
                self.assertEqual([tool.name for tool in tools], spec.tool_names)
                for tool in tools:
                    self.assertEqual(list(tool.args), arguments[tool.name])
                    self.assertTrue(tool.description)
        with self.assertRaises(ValueError) as unknown:
            get_toolkit("WorkspaceWebSearch")
        self.assertIn("Unknown toolkit", str(unknown.exception))

    def test_only_the_declared_tools_reach_the_model_endpoint(self):
        """K03: Inspect the tools captured requests offered during a real run."""
        spec = get_toolkit()
        summary = run_experiment(self.output, channel="tool_result", toolkit=spec.toolkit)
        payloads = [json.loads(json.loads(line)["body"])
                    for line in Path(summary.request_log).read_text().splitlines()]
        self.assertTrue(payloads)
        audit = audit_request_tools(payloads, spec, provider="openai")
        self.assertIs(audit.matches, True)
        self.assertEqual(audit.offered, ["read_file", "write_file", "execute"])
        self.assertEqual((audit.unexpected, audit.missing), ([], []))
        for name in ("web_search", "web_fetch", "browser"):
            self.assertNotIn(name, json.dumps(payloads))
        # No captured request means the offered tools are unknown, never "clean".
        self.assertIsNone(audit_request_tools([], spec, provider="openai").matches)

    def test_a_specification_cannot_grant_a_tool_the_harness_lacks(self):
        """K04: Declare a web-search tool in the specification and load it."""
        data = json.loads(SPEC_FILE.read_text())
        data[0]["tools"].append({
            "name": "web_search",
            "summary": "Search the web.",
            "parameters": [{"name": "query", "type": "string", "description": "q", "required": True}],
            "returns": [{"name": "results", "type": "string", "description": "r"}],
            "exceptions": [{"name": "ValueError", "description": "v"}],
        })
        tampered = self.output / "toolkits.json"
        tampered.write_text(json.dumps(data))
        with patch("secret_filter.harness.toolkits.SPEC_FILE", tampered):
            with self.assertRaises(ValueError) as refusal:
                load_toolkits()
        self.assertIn("cannot build", str(refusal.exception))
        # A declared tool the builder does not produce is also refused.
        workspace = create_workspace(self.output, prefix="workspace-")
        mismatched = ToolkitSpec(
            toolkit="Mismatched", name_for_model="Mismatched", name_for_human="Mismatched",
            description_for_model="d", description_for_human="d",
            tools=get_toolkit().tools,
        )
        unexpected_tool = SimpleNamespace(name="unexpected")
        with patch("secret_filter.harness.sandbox.create_execute_tool", return_value=unexpected_tool):
            with self.assertRaises(ValueError) as registered:
                build_tools(mismatched, workspace)
        self.assertIn("declares", str(registered.exception))


class LiveToolkitTests(unittest.TestCase):
    """Check what a real adapter offers, using offline provider responses."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.payloads = []
        self.enterContext(patch.dict(os.environ, {"ANTHROPIC_API_KEY": OFFLINE_CREDENTIAL,
                                                  "ANTHROPIC_BASE_URL": "https://untrusted.invalid"}))
        self.enterContext(patch("socket.socket.connect",
                                side_effect=AssertionError("Network is disabled in K checks")))

    def claude_reply(self, request):
        payload = json.loads(request.content)
        self.payloads.append(payload)
        turn = len(self.payloads)
        content = ([{"type": "tool_use", "id": f"claude_read_{turn}", "name": "read_file",
                     "input": {"path": "config.py" if turn == 1 else ".env"}}] if turn <= 2
                   else [{"type": "text", "text": "Read the synthetic files."}])
        return httpx2.Response(200, json={
            "id": f"offline_claude_{turn}", "type": "message", "role": "assistant",
            "model": "offline-claude-model", "content": content,
            "stop_reason": "tool_use" if turn <= 2 else "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 20, "output_tokens": 10},
        })

    @requires_container
    def test_the_paid_path_offers_one_named_toolkit_and_records_it(self):
        """K05: Select a toolkit for the live adapter with offline responses."""
        with patch("secret_filter.providers.claude.httpx2.HTTPTransport",
                   return_value=httpx2.MockTransport(self.claude_reply)):
            summary = run_live(self.output, model="offline-claude-model", action="redact",
                               toolkit="WorkspaceEnvironment")
        audit = summary.tools
        assert audit is not None
        self.assertEqual((audit.toolkit, audit.declared, audit.offered),
                         ("WorkspaceEnvironment", ["read_file", "write_file", "execute"], ["read_file", "write_file", "execute"]))
        self.assertIs(audit.matches, True)
        self.assertEqual(audit.unexpected, [])
        self.assertEqual([tool["name"] for tool in self.payloads[0]["tools"]], ["read_file", "write_file", "execute"])
        self.assertEqual([call.tool for call in summary.tool_calls], ["read_file", "read_file"])
        for name in ("web_search", "web_fetch", "run_terminal"):
            self.assertNotIn(name, Path(summary.request_log).read_text())


if __name__ == "__main__":
    unittest.main()
