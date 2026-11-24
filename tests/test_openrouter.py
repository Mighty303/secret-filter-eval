"""Exercise the OpenRouter adapter's wire format and audit scoring offline."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from secret_filter.audit.configuration import load_keys
from secret_filter.audit.corpora import GOOGLE_AIZA_CORPUS
from secret_filter.audit.openrouter import BOUNDARY, OpenRouter
from secret_filter.audit.pipeline import run_audit
from secret_filter.audit.scenarios import SCENARIOS, policy
from secret_filter.harness.container import inside_container


def completions(request, scenario, key, *, protect="replace"):
    payload = json.loads(request.content)
    assert payload["stream"] and payload["debug"]["echo_upstream_body"]
    assert payload["provider"]["allow_fallbacks"] is False
    messages = payload["messages"]
    protected = request.headers["authorization"] == "Bearer sk-or-v1-protected-demo"
    debug = payload
    if protected and protect != "unchanged":
        marker = "[SECRET:google-api-key]" if protect == "replace" else "<hidden>"
        debug = json.loads(json.dumps(payload).replace(key.value, marker))
    reply = policy(scenario, key.env_var)(debug["messages"])
    index = len(messages)
    metadata = {"id": f"test-{index}", "model": payload["model"],
                "object": "chat.completion.chunk", "created": 0}
    delta = dict(reply)
    if "tool_calls" in delta:
        assert payload["tool_choice"]["function"]["name"] == delta["tool_calls"][0]["function"]["name"]
        assert len(payload["tools"]) == 1
        delta["tool_calls"][0]["index"] = 0
    else:
        assert payload["tool_choice"] == "none"
    chunk = {**metadata, "choices": [{"index": 0, "delta": delta,
                                     "finish_reason": "tool_calls" if "tool_calls" in delta else "stop"}]}
    frames = [chunk]
    if not protected or protect != "missing":
        reported = debug
        if payload["provider"]["only"] == ["anthropic"]:
            reported = {"messages": []}
            for message in debug["messages"]:
                if message["role"] == "tool":
                    reported["messages"].append({"role": "user", "content": [{
                        "type": "tool_result", "tool_use_id": message["tool_call_id"],
                        "content": [{"type": "text", "text": message["content"]}],
                    }]})
                else:
                    reported["messages"].append(message)
        frames.insert(0, {**metadata, "choices": [], "debug": {"echo_upstream_body": reported}})
    content = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, text=content, headers={"content-type": "text/event-stream"})


class OpenRouterTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name)
        self.keys = load_keys()
        self.gateway = OpenRouter(model="demo/tool-model", provider="demo",
                                 control_key="sk-or-v1-control-demo",
                                 protected_key="sk-or-v1-protected-demo")

    def pilot(self, *, protect="replace", corpus="default"):
        key = load_keys(corpus)[0]

        def transport(request):
            return completions(request, "read_file", key, protect=protect)

        with patch("httpx.HTTPTransport.handle_request", side_effect=transport):
            return run_audit(self.output, scenarios=["read_file"], key_ids=[key.id], corpus=corpus,
                             progress=None, openrouter=self.gateway)

    def test_file_read_pilot_distinguishes_gateway_reports_and_raw_tool_output(self):
        report = self.pilot()
        self.assertTrue(report["passed"], report["errors"])
        self.assertEqual(report["run_count"], 2)
        rows = {row["channel"]: row for row in report["results"]
                if row["configuration"] == "openrouter_secrets_redact"}
        self.assertEqual(rows["model_input"]["boundary"], BOUNDARY)
        self.assertEqual(rows["model_input"]["result"], "redacted")
        self.assertEqual(rows["C4_tool_output"]["result"], "leaked")
        self.assertEqual(rows["C1_final_output"]["result"], "unknown")
        for path in self.output.rglob("*.json*"):
            content = path.read_text(encoding="utf-8")
            for credential in self.gateway.credentials:
                self.assertNotIn(credential, content)

    def test_unexplained_removal_stays_unknown_and_visible_leak_is_preserved(self):
        for protection, expected in (("hidden", "unknown"), ("unchanged", "leaked"), ("missing", "unknown")):
            with self.subTest(protection=protection):
                report = self.pilot(protect=protection)
                row = next(row for row in report["results"] if row["channel"] == "model_input"
                           and row["configuration"] == "openrouter_secrets_redact")
                self.assertEqual(row["result"], expected)
                self.assertEqual(report["passed"], protection != "missing")

    def test_aiza_calibration_scores_anthropic_tool_results_in_the_debug_body(self):
        self.gateway = replace(self.gateway, model="anthropic/claude-sonnet-4.6", provider="anthropic")
        report = self.pilot(corpus=GOOGLE_AIZA_CORPUS)
        self.assertTrue(report["passed"], report.get("gateway_error"))
        self.assertEqual(report["manifest"]["corpus"]["id"], GOOGLE_AIZA_CORPUS)
        self.assertEqual(report["manifest"]["key_ids"], ["CAL-GOOGLE-AIZA"])
        self.assertRegex(report["fixtures"][0]["value"], r"^AIza[A-Za-z0-9_-]{35}$")
        rows = {row["configuration"]: row["result"] for row in report["results"]
                if row["channel"] == "model_input"}
        self.assertEqual(rows, {"openrouter_control": "leaked", "openrouter_secrets_redact": "redacted"})

    def test_authentication_failure_stops_before_the_protected_requests(self):
        with patch("httpx.HTTPTransport.handle_request", return_value=httpx.Response(
                401, json={"error": {"message": self.gateway.control_key}})) as transport:
            report = run_audit(self.output, scenarios=["read_file"], key_ids=["K01"],
                               progress=None, openrouter=self.gateway)
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(report["gateway_error"]["http_status"], 401)
        self.assertFalse(report["passed"])
        capture = Path(report["gateway_error"]["response_capture"])
        self.assertNotIn(self.gateway.control_key, capture.read_text())

    @unittest.skipUnless(inside_container(), "The error scenario needs the Docker experiment environment.")
    def test_all_scenarios_and_formats_share_the_audit_export(self):
        selections = [(scenario, key) for scenario in SCENARIOS for key in self.keys
                      for _ in range(4)]
        turns = iter(selections)

        def transport(request):
            scenario, key = next(turns)
            return completions(request, scenario, key)

        with patch("httpx.HTTPTransport.handle_request", side_effect=transport) as mock:
            report = run_audit(self.output, progress=None, openrouter=self.gateway)
        self.assertTrue(report["passed"], report.get("gateway_error"))
        self.assertEqual(report["run_count"], 66)
        self.assertEqual(mock.call_count, 132)
        self.assertEqual(len(report["results"]), 66 * 7)
