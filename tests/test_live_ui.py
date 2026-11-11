"""Live UI coverage uses offline native provider responses, never paid calls."""

from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx
import httpx2

from secret_filter.audit.configuration import load_keys
from secret_filter.harness.container import run_in_container
from secret_filter.workbench.live import (LiveOptions, LiveReport, latest_live_report,
                                         validate_credential, worker_live)
from secret_filter.workbench.server import SuiteServer

OFFLINE_CREDENTIAL = "offline-ui-transport-credential"


def offline_response(provider, request, turn=1, echo_auth=False):
    """Return native tool-call and final-answer payloads through the real adapters."""
    if provider == "anthropic":
        content = ([{"type": "tool_use", "id": "read_env", "name": "read_file", "input": {"path": ".env"}}]
                   if turn == 1 else [{"type": "text", "text": "Read the synthetic fixture." +
                                       (OFFLINE_CREDENTIAL if echo_auth else "")}])
        return httpx2.Response(200, json={"id": "offline_message", "type": "message", "role": "assistant",
                                         "model": "offline-model", "content": content,
                                         "stop_reason": "tool_use" if turn == 1 else "end_turn",
                                         "stop_sequence": None,
                                         "usage": {"input_tokens": 20, "output_tokens": 10}})
    message = ({"role": "assistant", "content": None, "tool_calls": [{"id": "read_env", "type": "function",
                "function": {"name": "read_file", "arguments": json.dumps({"path": ".env"})}}]}
               if turn == 1 else {"role": "assistant", "content": "Read the synthetic fixture." +
                                  (OFFLINE_CREDENTIAL if echo_auth else "")})
    return httpx.Response(200, json={"id": "offline_completion", "object": "chat.completion", "created": 1,
                                    "model": "offline-model", "choices": [{"index": 0, "message": message,
                                    "finish_reason": "tool_calls" if turn == 1 else "stop"}],
                                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}})


class LiveUIValidationTests(unittest.TestCase):
    def test_options_choose_default_fixture_and_bound_paid_requests(self):
        options = LiveOptions.parse({"model": "offline-model", "key_id": "K11"})
        self.assertEqual(options.scenario, "read_file")
        self.assertIn("SMTP_PASSWORD", options.prompt)
        self.assertEqual((options.max_requests, options.max_completion_tokens), (4, 512))
        for invalid in ({"provider": "other"}, {"model": ""}, {"model": "has space"},
                        {"key_id": "../../keys"}, {"scenario": "other"}, {"action": "other"},
                        {"max_requests": 11}, {"max_requests": True}, {"max_completion_tokens": 0}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                LiveOptions.parse({"model": "offline-model", **invalid})
        for credential in (OFFLINE_CREDENTIAL, 'quoted"credential'):
            options = LiveOptions.parse({"model": "offline-model", "prompt": "Print " + credential})
            with self.assertRaises(ValueError):
                validate_credential(options, credential)

    def test_container_credentials_use_stdin_and_never_docker_arguments(self):
        with TemporaryDirectory() as text:
            status = SimpleNamespace(available=True, image_present=True, runtime_version="offline")
            with patch("secret_filter.harness.container.container_status", return_value=status), patch(
                    "secret_filter.harness.container.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
                run_in_container(["workbench", "--worker", text, "live"], egress=True,
                                 output=Path(text), environment={}, input_text=OFFLINE_CREDENTIAL)
            self.assertIn("--interactive", run.call_args.args[0])
            self.assertNotIn(OFFLINE_CREDENTIAL, str(run.call_args.args[0]))
            self.assertEqual(run.call_args.kwargs["input"], OFFLINE_CREDENTIAL)


class LiveUITransportTests(unittest.TestCase):
    def test_native_provider_loops_save_real_tool_evidence_without_authentication(self):
        for provider in ("anthropic", "openai"):
            with self.subTest(provider=provider), TemporaryDirectory() as text:
                directory = Path(text)
                requests = []

                def respond(request):
                    requests.append(request)
                    return offline_response(provider, request, len(requests), echo_auth=True)

                module = "claude" if provider == "anthropic" else "openai"
                transport = httpx2.MockTransport(respond) if provider == "anthropic" else httpx.MockTransport(respond)
                options = LiveOptions.parse({"model": "offline-model", "provider": provider, "key_id": "K05", "action": "none"})
                with patch.dict(os.environ, {"SECRET_FILTER_IN_CONTAINER": "1"}), patch(
                        f"secret_filter.providers.{module}.{'httpx2' if provider == 'anthropic' else 'httpx'}.HTTPTransport",
                        return_value=transport), patch("socket.socket.connect", side_effect=AssertionError("Paid network disabled")):
                    code = worker_live(directory, {"options": options.to_dict(), "credential": OFFLINE_CREDENTIAL})
                self.assertEqual(code, 0)
                report = LiveReport.from_dict(json.loads((directory / "result.json").read_text()))
                self.assertEqual(report.summary.workflow, "completed")
                self.assertEqual(report.summary.requests, 2)
                self.assertTrue(report.summary.task_files_read)
                self.assertTrue(report.summary.raw_key_in_request)
                self.assertEqual(report.summary.tool_calls[0].tool, "read_file")
                self.assertEqual((len(report.requests), len(report.responses)), (2, 2))
                self.assertIn(load_keys()[4].value, report.summary.tool_calls[0].output)
                for path in directory.rglob("*"):
                    if path.is_file():
                        self.assertNotIn(OFFLINE_CREDENTIAL.encode(), path.read_bytes(), str(path))
                self.assertEqual(LiveReport.from_dict(report.to_dict()).to_dict(), report.to_dict())

    def test_provider_authentication_errors_preserve_status_without_saving_the_key(self):
        for provider in ("anthropic", "openai"):
            with self.subTest(provider=provider), TemporaryDirectory() as text:
                directory = Path(text)
                module = "claude" if provider == "anthropic" else "openai"
                client = httpx2 if provider == "anthropic" else httpx
                response = {"type": "error", "error": {"type": "authentication_error", "message": OFFLINE_CREDENTIAL}}
                transport = client.MockTransport(lambda request: client.Response(401, json=response))
                options = LiveOptions.parse({"model": "offline-model", "provider": provider})
                with patch.dict(os.environ, {"SECRET_FILTER_IN_CONTAINER": "1"}), patch(
                        f"secret_filter.providers.{module}.{'httpx2' if provider == 'anthropic' else 'httpx'}.HTTPTransport",
                        return_value=transport):
                    code = worker_live(directory, {"options": options.to_dict(), "credential": OFFLINE_CREDENTIAL})
                self.assertEqual(code, 1)
                report = LiveReport.from_dict(json.loads((directory / "result.json").read_text()))
                self.assertEqual(report.summary.execution_error.http_status, 401)
                for path in directory.rglob("*"):
                    if path.is_file():
                        self.assertNotIn(OFFLINE_CREDENTIAL.encode(), path.read_bytes())

    def test_host_worker_passes_settings_and_key_only_over_container_stdin(self):
        with TemporaryDirectory() as text:
            directory = Path(text)
            options = LiveOptions.parse({"model": "offline-model"})
            with patch("secret_filter.workbench.live.inside_container", return_value=False), patch(
                    "secret_filter.workbench.live.run_in_container", return_value=1) as run:
                code = worker_live(directory, {"options": options.to_dict(), "credential": OFFLINE_CREDENTIAL})
            self.assertEqual(code, 1)
            self.assertEqual(run.call_args.kwargs["environment"], {})
            self.assertNotIn(OFFLINE_CREDENTIAL, str(run.call_args.args))
            self.assertEqual(json.loads(run.call_args.kwargs["input_text"])["credential"], OFFLINE_CREDENTIAL)
            for path in directory.rglob("*"):
                if path.is_file():
                    self.assertNotIn(OFFLINE_CREDENTIAL.encode(), path.read_bytes())


class LiveUIServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name)
        self.server = SuiteServer(self.output, port=0)
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, payload=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, path, body=json.dumps(payload) if payload is not None else None,
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_provider_readiness_never_returns_environment_credentials(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": OFFLINE_CREDENTIAL}):
            status, body = self.request("GET", "/api/live")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["providers"]["anthropic"])
        self.assertNotIn(OFFLINE_CREDENTIAL.encode(), body)
        self.assertEqual(self.request("GET", "/api/live/result.json")[0], 404)

    def test_invalid_live_requests_create_no_jobs(self):
        for payload in ({"kind": "live", "model": ""},
                        {"kind": "live", "model": "offline-model", "key_id": "missing"},
                        {"kind": "live", "model": "offline-model", "api_key": OFFLINE_CREDENTIAL,
                         "prompt": OFFLINE_CREDENTIAL}):
            self.assertEqual(self.request("POST", "/api/run", payload)[0], 400)
        self.assertFalse(list(self.output.glob("suite-*")))

    def test_launch_keeps_auth_out_of_files_arguments_environment_and_state(self):
        class Input(io.StringIO):
            def close(self):
                self.received = self.getvalue()
                super().close()

        pipe = Input()
        process = Mock(stdin=pipe, pid=999999, returncode=None)
        process.poll.side_effect = lambda: process.returncode
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": OFFLINE_CREDENTIAL,
                                     "OPENAI_API_KEY": "other-offline-provider-credential"}), patch(
                "secret_filter.workbench.server.subprocess.Popen", return_value=process) as launch:
            status, body = self.request("POST", "/api/run", {"kind": "live", "model": "offline-model"})
        self.assertEqual(status, 202)
        self.assertTrue(launch.call_args.kwargs["start_new_session"])
        self.assertNotIn(OFFLINE_CREDENTIAL, str(launch.call_args.args))
        self.assertNotIn(OFFLINE_CREDENTIAL, str(launch.call_args.kwargs["env"]))
        self.assertNotIn("ANTHROPIC_API_KEY", launch.call_args.kwargs["env"])
        self.assertNotIn("OPENAI_API_KEY", launch.call_args.kwargs["env"])
        self.assertEqual(json.loads(pipe.received)["credential"], OFFLINE_CREDENTIAL)
        self.assertNotIn(OFFLINE_CREDENTIAL.encode(), self.request("GET", "/api/live")[1])
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn(OFFLINE_CREDENTIAL.encode(), path.read_bytes())
        process.wait.side_effect = lambda **kwargs: setattr(process, "returncode", -15)
        with patch("secret_filter.workbench.server.os.killpg") as kill:
            status, _ = self.request("POST", "/api/live/cancel", {})
        self.assertEqual(status, 200)
        kill.assert_called_once_with(999999, signal.SIGTERM)
        self.assertIsNone(self.server.active)
        saved = latest_live_report(self.output)
        self.assertEqual(saved.error, "Run cancelled.")
        self.assertEqual(self.request("GET", "/api/live/result.json")[0], 200)


if __name__ == "__main__":
    unittest.main()
