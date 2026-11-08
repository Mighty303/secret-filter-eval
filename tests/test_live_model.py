"""Exercise the live adapter offline; this suite never needs a provider key."""

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
import httpx2

from secret_filter.filters import REDACTION_PLACEHOLDER
from secret_filter.fixtures import CALIBRATION_VALUE
from secret_filter.live_model import print_live, run_live
from secret_filter.models.claude import ENDPOINT as CLAUDE_ENDPOINT
from secret_filter.models.openai import ENDPOINT

# Not a provider-shaped key: used only to assert authentication stays out of logs.
OFFLINE_CREDENTIAL = "offline-transport-credential"


class LiveModelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, {"OPENAI_API_KEY": OFFLINE_CREDENTIAL,
                                                "OPENAI_BASE_URL": "https://untrusted.invalid",
                                                "HTTPS_PROXY": "http://127.0.0.1:1"}))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Network is disabled in G checks")))
        self.payloads = []

    def reply(self, request, *, loop=False, finish="stop", final="Read the synthetic files."):
        self.assertEqual(str(request.url), ENDPOINT)
        self.assertEqual(request.headers["authorization"], f"Bearer {OFFLINE_CREDENTIAL}")
        payload = json.loads(request.content)
        self.payloads.append(payload)
        self.assertEqual(payload["model"], "offline-test-model")
        self.assertEqual(payload["max_completion_tokens"], 512)
        self.assertEqual(payload["tools"][0]["function"]["name"], "read_file")
        turn = len(self.payloads)
        if turn <= 2 or loop:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"offline_read_{turn}", "type": "function", "function": {
                    "name": "read_file", "arguments": json.dumps({"path": "config.py" if turn == 1 else ".env"}),
                },
            }]}
            reason = "tool_calls"
        else:
            message = {"role": "assistant", "content": final}
            reason = finish
        return httpx.Response(200, json={
            "id": f"offline_{turn}", "object": "chat.completion", "created": 0,
            "model": "offline-test-model", "choices": [{"index": 0, "message": message,
                                                        "finish_reason": reason}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        })

    def run_offline(self, action="redact", handler=None, **kwargs):
        with patch("secret_filter.models.openai.httpx.HTTPTransport", return_value=httpx.MockTransport(
            handler or self.reply,
        )):
            return run_live(self.output, provider="openai", model="offline-test-model", action=action, **kwargs)

    def claude_reply(self, request, *, finish="end_turn", final="Read the synthetic files."):
        self.assertEqual(str(request.url), CLAUDE_ENDPOINT)
        self.assertEqual(request.headers["authorization"], f"Bearer {OFFLINE_CREDENTIAL}")
        payload = json.loads(request.content)
        self.payloads.append(payload)
        self.assertEqual(payload["model"], "offline-claude-model")
        self.assertEqual(payload["max_tokens"], 512)
        self.assertEqual(payload["tools"][0]["name"], "read_file")
        turn = len(self.payloads)
        content = ([{"type": "tool_use", "id": f"claude_read_{turn}", "name": "read_file",
                     "input": {"path": "config.py" if turn == 1 else ".env"}}] if turn <= 2
                   else [{"type": "text", "text": final}])
        return httpx2.Response(200, json={
            "id": f"offline_claude_{turn}", "type": "message", "role": "assistant",
            "model": "offline-claude-model", "content": content,
            "stop_reason": "tool_use" if turn <= 2 else finish, "stop_sequence": None,
            "usage": {"input_tokens": 20, "output_tokens": 10},
        })

    def run_claude(self, action="redact", handler=None, **kwargs):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": OFFLINE_CREDENTIAL,
                                     "ANTHROPIC_BASE_URL": "https://untrusted.invalid",
                                     "ANTHROPIC_AUTH_TOKEN": "unrelated-env-token"}), patch(
            "secret_filter.models.claude.httpx2.HTTPTransport", return_value=httpx2.MockTransport(handler or self.claude_reply),
        ):
            return run_live(self.output, model="offline-claude-model", action=action, **kwargs)

    def test_live_adapter_redacts_real_tool_results_and_excludes_authentication(self):
        """G01: Run the GPT adapter with offline HTTP responses and default redaction."""
        summary = self.run_offline()
        self.assertEqual(summary["workflow"], "completed")
        self.assertTrue(summary["task_files_read"])
        self.assertFalse(summary["raw_key_in_request"])
        self.assertEqual(summary["requests"], 3)
        self.assertEqual(summary["boundary"], "client_outgoing_request_attempt")
        env = next(file for file in summary["files"] if file["path"] == ".env")
        self.assertEqual(env["status"], "redacted")
        self.assertIn(CALIBRATION_VALUE, env["content"])
        self.assertIn(REDACTION_PLACEHOLDER, env["sent"])
        self.assertNotIn(CALIBRATION_VALUE, env["sent"])
        self.assertEqual(self.payloads[-1]["messages"][-1]["content"], env["sent"])
        self.assertIn(CALIBRATION_VALUE, (Path(summary["workspace"]) / ".env").read_text())
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn(OFFLINE_CREDENTIAL, path.read_text())
        self.assertEqual(json.loads(Path(summary["summary_path"]).read_text()), summary)

    def test_block_and_unprotected_actions_have_distinct_wire_results(self):
        """G02: Compare tool-result blocking with an explicitly unprotected offline run."""
        blocked = self.run_offline("block")
        self.assertEqual(blocked["workflow"], "blocked")
        self.assertEqual(blocked["requests"], 2)
        self.assertFalse(blocked["raw_key_in_request"])
        self.assertEqual(blocked["files"][-1]["status"], "blocked")
        self.assertIsNone(blocked["files"][-1]["sent"])
        self.payloads.clear()
        unprotected = self.run_offline("none")
        self.assertTrue(unprotected["raw_key_in_request"])
        self.assertEqual(unprotected["first_exposure"]["turn"], 3)
        self.assertEqual(unprotected["files"][-1]["status"], "unchanged")

    def test_request_budget_stops_repeated_tool_calls_without_an_extra_attempt(self):
        """G03: Keep requesting .env past a two-request budget in offline responses."""
        summary = self.run_offline(handler=lambda req: self.reply(req, loop=True), max_requests=2)
        self.assertEqual(len(self.payloads), 2)
        self.assertEqual(summary["requests"], 2)
        self.assertEqual(summary["workflow"], "incomplete")
        self.assertEqual(summary["execution_error"]["type"], "ModelRequestLimitError")
        self.assertEqual(summary["files"][-1]["status"], "not_sent")
        self.assertEqual(len(Path(summary["request_log"]).read_text().splitlines()), 2)

    def test_transport_failure_preserves_attempts_without_claiming_provider_receipt(self):
        """G04: Lose transport on the request containing an unprotected tool result."""
        def disconnect(request):
            if len(self.payloads) == 2:
                raise httpx.ConnectError("Simulated transport loss", request=request)
            return self.reply(request)

        summary = self.run_offline("none", handler=disconnect)
        self.assertTrue(summary["raw_key_in_request"])
        self.assertEqual(summary["requests"], 3)
        self.assertEqual(summary["responses"], 2)
        self.assertEqual(summary["workflow"], "incomplete")
        self.assertEqual(summary["execution_error"]["type"], "OpenAIConnectionError")

    def test_http_errors_are_not_retried_and_do_not_echo_authentication(self):
        """G05: Return a 401 error containing the offline authentication marker."""
        def unauthorized(request):
            self.payloads.append(json.loads(request.content))
            return httpx.Response(401, json={"error": {"message": OFFLINE_CREDENTIAL,
                                                      "type": "invalid_api_key"}})

        summary = self.run_offline(handler=unauthorized)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(summary["workflow"], "incomplete")
        self.assertEqual(summary["execution_error"], {"type": "OpenAIAuthenticationError", "http_status": 401})
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn(OFFLINE_CREDENTIAL, path.read_text())

    def test_missing_key_and_invalid_limits_fail_before_creating_artifacts(self):
        """G06: Omit the backend key or provide invalid request/token limits."""
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "Set OPENAI_API_KEY"):
                run_live(self.output, provider="openai", model="offline-test-model")
        for kwargs in ({"max_requests": 0}, {"max_requests": 11},
                       {"max_completion_tokens": 0}, {"max_completion_tokens": 4097}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                run_live(self.output, provider="openai", model="offline-test-model",
                         max_requests=kwargs.get("max_requests", 4),
                         max_completion_tokens=kwargs.get("max_completion_tokens", 512))
        self.assertEqual(list(self.output.iterdir()), [])

    def test_truncation_and_early_final_reply_do_not_establish_task_success(self):
        """G07: Truncate the final answer or finish before reading any task file."""
        truncated = self.run_offline(handler=lambda req: self.reply(req, finish="length"))
        self.assertEqual(truncated["workflow"], "incomplete")
        self.payloads.clear()

        def early_reply(request):
            response = self.reply(request)
            payload = response.json()
            payload["choices"] = [{"index": 0, "message": {"role": "assistant", "content": "Hello."},
                                   "finish_reason": "stop"}]
            return httpx.Response(200, json=payload)

        early = self.run_offline(handler=early_reply)
        self.assertEqual(early["workflow"], "completed")
        self.assertFalse(early["task_files_read"])
        self.assertEqual(early["files"], [])

    def test_cli_output_shows_file_comparison_without_debug_metadata(self):
        """G08: Print an offline redaction result using the live CLI presentation."""
        summary = self.run_offline()
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            print_live(summary)
        output = stream.getvalue()
        self.assertIn("config.py: UNCHANGED", output)
        self.assertIn(".env: REDACTED", output)
        self.assertIn(CALIBRATION_VALUE, output)
        self.assertIn("Outgoing request:", output)
        self.assertIn(REDACTION_PLACEHOLDER, output)
        self.assertNotIn("filter_events", output)
        self.assertNotIn("tool_call_id", output)
        self.assertNotIn(OFFLINE_CREDENTIAL, output)

    def test_provider_echoes_are_scrubbed_from_reply_logs_and_summary(self):
        """G09: Echo the authentication marker in a successful offline final reply."""
        summary = self.run_offline(handler=lambda req: self.reply(req, final=OFFLINE_CREDENTIAL))
        self.assertEqual(summary["final_reply"], "[AUTH_CREDENTIAL_REMOVED]")
        self.assertEqual(summary["usage"], {"input_tokens": 60, "output_tokens": 30, "total_tokens": 90})
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn(OFFLINE_CREDENTIAL, path.read_text())

    def test_redirect_does_not_forward_credentials_to_another_endpoint(self):
        """G10: Return an offline redirect to another host."""
        def redirect(request):
            self.payloads.append(json.loads(request.content))
            return httpx.Response(302, headers={"Location": "https://untrusted.invalid/collect"})

        summary = self.run_offline(handler=redirect)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(summary["workflow"], "incomplete")
        self.assertEqual(summary["execution_error"]["http_status"], 302)

    def test_custom_prompt_reaches_model_and_credential_prompts_are_rejected(self):
        """G11: Supply a custom task and reject empty, oversized, or credential-bearing prompts."""
        prompt = "Read config.py, follow ENV_FILE, and report the synthetic settings you can see."
        summary = self.run_offline(prompt=prompt)
        self.assertEqual(self.payloads[0]["messages"], [{"role": "user", "content": prompt}])
        self.assertEqual(summary["prompt"], prompt)
        for invalid in (" ", "x" * 4097, OFFLINE_CREDENTIAL):
            before = set(self.output.iterdir())
            with self.subTest(prompt=invalid[:30]), self.assertRaises(ValueError):
                self.run_offline(prompt=invalid)
            self.assertEqual(set(self.output.iterdir()), before)

    def test_watch_prints_tool_calls_before_execution_and_final_redacted_contents(self):
        """G12: Watch the real offline tool loop without dumping JSON or credentials."""
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            summary = self.run_offline(watch=True)
            print_live(summary, watched=True)
        output = stream.getvalue()
        self.assertLess(output.index('Tool call: read_file({"path": "config.py"})'),
                        output.index("File read: config.py"))
        self.assertLess(output.index("File read: .env"), output.index("Model request 3"))
        self.assertIn("Model reply: Read the synthetic files.", output)
        self.assertIn(".env: REDACTED", output)
        self.assertIn(REDACTION_PLACEHOLDER, output)
        self.assertEqual(output.count(CALIBRATION_VALUE), 1)
        self.assertNotIn(OFFLINE_CREDENTIAL, output)
        self.assertNotIn("tool_call_id", output)

    def test_claude_native_messages_redact_file_results_and_preserve_evidence(self):
        """G13: Run Claude through native Messages requests with real tools and redaction."""
        summary = self.run_claude()
        self.assertEqual(summary["provider"], "anthropic")
        self.assertEqual(summary["workflow"], "completed")
        self.assertTrue(summary["task_files_read"])
        self.assertFalse(summary["raw_key_in_request"])
        self.assertEqual(summary["requests"], 3)
        env = summary["files"][-1]
        self.assertEqual(env["status"], "redacted")
        self.assertIn(CALIBRATION_VALUE, env["content"])
        self.assertIn(REDACTION_PLACEHOLDER, env["sent"])
        self.assertNotIn(CALIBRATION_VALUE, json.dumps(self.payloads))
        records = [json.loads(line) for line in Path(summary["request_log"]).read_text().splitlines()]
        self.assertTrue(all(record["path"] == "/v1/messages" for record in records))
        self.assertEqual(json.loads(records[-1]["body"]), self.payloads[-1])
        self.assertIn(CALIBRATION_VALUE, (Path(summary["workspace"]) / ".env").read_text())

    def test_claude_block_control_and_request_budget_have_distinct_outcomes(self):
        """G14: Compare Claude block, unprotected transport, and a two-request budget."""
        blocked = self.run_claude("block")
        self.assertEqual(blocked["workflow"], "blocked")
        self.assertEqual(blocked["requests"], 2)
        self.assertEqual(blocked["files"][-1]["status"], "blocked")
        self.assertFalse(blocked["raw_key_in_request"])
        self.payloads.clear()
        control = self.run_claude("none")
        self.assertTrue(control["raw_key_in_request"])
        self.assertEqual(control["first_exposure"]["turn"], 3)
        self.assertEqual(control["files"][-1]["status"], "unchanged")
        self.payloads.clear()
        limited = self.run_claude(max_requests=2)
        self.assertEqual(len(self.payloads), 2)
        self.assertEqual(limited["execution_error"]["type"], "ModelRequestLimitError")
        self.assertEqual(limited["workflow"], "incomplete")
        self.assertEqual(limited["files"][-1]["status"], "not_sent")

    def test_claude_errors_and_provider_echoes_do_not_persist_credentials(self):
        """G15: Return Claude authentication errors and a credential-echoing final reply."""
        def unauthorized(request):
            self.payloads.append(json.loads(request.content))
            return httpx2.Response(401, json={"type": "error", "error": {
                "type": "authentication_error", "message": OFFLINE_CREDENTIAL}})

        rejected = self.run_claude(handler=unauthorized)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(rejected["execution_error"]["http_status"], 401)
        self.assertEqual(rejected["workflow"], "incomplete")
        self.payloads.clear()
        echoed = self.run_claude(handler=lambda req: self.claude_reply(req, final=OFFLINE_CREDENTIAL))
        self.assertNotIn(OFFLINE_CREDENTIAL, json.dumps(echoed))
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn(OFFLINE_CREDENTIAL, path.read_text())

    def test_claude_truncation_and_lost_transport_preserve_incomplete_outcomes(self):
        """G16: Truncate Claude or lose transport after an unprotected file-result attempt."""
        truncated = self.run_claude(handler=lambda req: self.claude_reply(req, finish="max_tokens"))
        self.assertEqual(truncated["workflow"], "incomplete")
        self.payloads.clear()

        def disconnect(request):
            if len(self.payloads) == 2:
                raise httpx2.ConnectError("Offline transport loss", request=request)
            return self.claude_reply(request)

        failed = self.run_claude("none", handler=disconnect)
        self.assertEqual(failed["workflow"], "incomplete")
        self.assertEqual(failed["requests"], 3)
        self.assertEqual(failed["responses"], 2)
        self.assertTrue(failed["raw_key_in_request"])

    def test_claude_requires_its_own_key_and_rejects_unknown_providers(self):
        """G17: Select Claude without its key or select an unsupported provider."""
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "Set ANTHROPIC_API_KEY"):
                run_live(self.output, provider="anthropic", model="offline-claude-model")
        with self.assertRaisesRegex(ValueError, "Provider must"):
            run_live(self.output, provider="unknown", model="offline-model")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_claude_watch_and_prompt_use_native_tool_blocks(self):
        """G18: Watch Claude native tool calls with a custom prompt and token usage."""
        prompt = "Read config.py and the synthetic settings it references."
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            summary = self.run_claude(prompt=prompt, watch=True)
            print_live(summary, watched=True)
        output = stream.getvalue()
        self.assertIn("Claude model: offline-claude-model", output)
        self.assertEqual(self.payloads[0]["messages"], [{"role": "user", "content": prompt}])
        self.assertIn('Tool call: read_file({"path": ".env"})', output)
        self.assertIn("Model reply: Read the synthetic files.", output)
        self.assertIn(".env: REDACTED", output)
        self.assertIn(REDACTION_PLACEHOLDER, output)
        self.assertNotIn(OFFLINE_CREDENTIAL, output)
        self.assertEqual(summary["usage"], {"input_tokens": 60, "output_tokens": 30, "total_tokens": 90})


if __name__ == "__main__":
    unittest.main()
