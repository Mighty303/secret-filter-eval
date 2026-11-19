"""Regression checks for shared tool evidence and PII middleware construction."""

from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langchain.agents.middleware.pii import PIIDetectionError
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from secret_filter.audit.configuration import configurations, middleware
from secret_filter.harness.agent import build_agent, invoke_agent
from secret_filter.harness.filters import create_filters, REDACTION_PLACEHOLDER
from secret_filter.fixtures import CALIBRATION_VALUE


class ToolModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class ToolObservationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.trace = self.workspace / "trace.jsonl"
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No provider network")))

    def run_tools(self, script):
        self.calls = []
        self.trace.write_text("")
        model = ToolModel(responses=[AIMessage(content="", tool_calls=script), AIMessage(content="Finished.")])
        return invoke_agent(build_agent(model, self.workspace, tool_calls=self.calls, trace=self.trace, watch=True),
                            "Run the tools", recursion_limit=20)

    def events(self):
        return [json.loads(line) for line in self.trace.read_text().splitlines()]

    def test_parallel_repeated_calls_keep_ids_raw_outputs_and_watched_results(self):
        (self.workspace / "first.env").write_text(CALIBRATION_VALUE)
        (self.workspace / "second.env").write_text("different content")
        script = [{"name": "read_file", "args": {"path": path}, "id": call_id}
                  for call_id, path in (("first", "first.env"), ("other", "second.env"), ("repeat", "first.env"))]
        watched = io.StringIO()
        with redirect_stdout(watched):
            self.run_tools(script)
        expected = {"first": CALIBRATION_VALUE, "other": "different content", "repeat": CALIBRATION_VALUE}
        self.assertEqual({call.call_id: call.output for call in self.calls}, expected)
        self.assertTrue(all(call.error is None for call in self.calls))
        logged = self.events()
        self.assertEqual(sum(event["event"] == "tool_start" for event in logged), 3)
        ended = [event["payload"] for event in logged if event["event"] == "tool_end"]
        self.assertEqual({message["tool_call_id"]: message["content"] for message in ended}, expected)
        self.assertEqual(len(ended), 3)
        self.assertEqual(watched.getvalue().count("Tool call:"), 3)
        self.assertEqual(watched.getvalue().count("Tool result ("), 3)

    def test_unknown_tools_invalid_arguments_and_recovered_errors_are_logged(self):
        for name, arguments in (("missing_tool", {}), ("read_file", {}),
                                ("write_file", {"path": "../outside.env", "content": "refused"})):
            with self.subTest(tool=name, arguments=arguments), redirect_stdout(io.StringIO()):
                state = self.run_tools([{"name": name, "args": arguments, "id": "failed"}])
                self.assertEqual(state["messages"][-1].content, "Finished.")
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.calls[0].arguments, arguments)
                self.assertTrue(self.calls[0].error)
                self.assertEqual(self.calls[0].output, self.calls[0].error)
                logged = self.events()
                self.assertEqual([event["event"] for event in logged], ["tool_start", "tool_end"])
                self.assertEqual(logged[1]["payload"]["tool_call_id"], "failed")
                self.assertEqual(logged[1]["payload"]["content"], self.calls[0].error)
                self.assertEqual(logged[1]["payload"]["status"], "error")

    def test_raised_exception_preserves_partial_records_and_immediate_log(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(FileNotFoundError):
            self.run_tools([{"name": "read_file", "args": {"path": "missing.env"}, "id": "missing"}])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].call_id, "missing")
        self.assertIsNone(self.calls[0].output)
        self.assertTrue(self.calls[0].error.startswith("FileNotFoundError:"))
        logged = self.events()
        self.assertEqual([event["event"] for event in logged], ["tool_start", "tool_error"])
        self.assertEqual(logged[0]["payload"], {"path": "missing.env"})
        self.assertIn(logged[1]["payload"], self.calls[0].error)


class PIIMiddlewareTests(unittest.TestCase):
    def test_both_factories_preserve_filtering_and_their_event_formats(self):
        configuration = next(item for item in configurations() if item.id == "langchain_documentation_calibration")
        for action in ("block", "redact"):
            with self.subTest(action=action):
                calibration_events, audit_events = [], []
                filters = [create_filters(input_filter=True, tool_filter=True, strategy=action,
                                          events=calibration_events)[0],
                           middleware(replace(configuration, action=action), audit_events)[0]]
                for instance in filters:
                    state = {"messages": [HumanMessage(content=CALIBRATION_VALUE), AIMessage(content="Reading"),
                                          ToolMessage(content=CALIBRATION_VALUE, tool_call_id="read")]}
                    if action == "block":
                        with self.assertRaises(PIIDetectionError):
                            instance.before_model(state, None)
                    else:
                        result = instance.before_model(state, None)
                        self.assertEqual(result["messages"][0].content, REDACTION_PLACEHOLDER)
                        self.assertEqual(result["messages"][-1].content, REDACTION_PLACEHOLDER)
                    self.assertEqual(state["messages"][-1].content, CALIBRATION_VALUE)
                self.assertTrue(calibration_events and audit_events)
                self.assertEqual([event.to_dict() for event in calibration_events],
                                 [{"strategy": action, **event} for event in audit_events])
                self.assertTrue(all(set(event) == {"matches"} for event in audit_events))

    def test_disabled_and_clean_controls_emit_no_filter_events(self):
        configuration = next(item for item in configurations() if item.id == "langchain_default")
        events = []
        self.assertEqual(create_filters(), [])
        self.assertEqual(middleware(configuration, events), [])
        for event_sink in (None, events):
            instance = create_filters(input_filter=True, events=event_sink)[0]
            self.assertIsNone(instance.before_model({"messages": [HumanMessage(content="Clean input")]}, None))
        self.assertEqual(events, [])
