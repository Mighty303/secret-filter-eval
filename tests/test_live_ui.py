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

import csv

from secret_filter.audit.configuration import load_keys
from secret_filter.harness.container import run_in_container
from secret_filter.workbench.live import (LiveKeyRun, LiveOptions, LiveReport, append_run_log, csv_path,
                                         latest_live_report, observe_key, save_report, validate_credential,
                                         worker_live, write_csv, log_row)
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


def conversation_turn(request) -> int:
    """1 until a tool result has been sent back, then 2; independent per key's conversation."""
    messages = json.loads(request.content)["messages"]
    returned = any(message.get("role") == "tool" or (
        isinstance(message.get("content"), list)
        and any(part.get("type") == "tool_result" for part in message["content"]))
        for message in messages)
    return 2 if returned else 1


def offline_patches(provider, respond):
    module = "claude" if provider == "anthropic" else "openai"
    client = httpx2 if provider == "anthropic" else httpx
    return (patch.dict(os.environ, {"SECRET_FILTER_IN_CONTAINER": "1"}),
            patch(f"secret_filter.providers.{module}.{client.__name__}.HTTPTransport",
                  return_value=client.MockTransport(respond)),
            patch("socket.socket.connect", side_effect=AssertionError("Paid network disabled")))


def run_offline(directory, payload, respond, provider="anthropic"):
    options = LiveOptions.parse({"model": "offline-model", "provider": provider, **payload})
    directory.mkdir(parents=True, exist_ok=True)  # The server creates it before the worker starts.
    first, second, third = offline_patches(provider, respond)
    with first, second, third:
        code = worker_live(directory, {"options": options.to_dict(), "credential": OFFLINE_CREDENTIAL})
    return code, LiveReport.from_dict(json.loads((directory / "result.json").read_text()))


def results(report):
    with csv_path(report).open() as stream:
        return {(row["key_id"], row["channel"]): row for row in csv.DictReader(stream)}


class LiveUIValidationTests(unittest.TestCase):
    def test_options_choose_default_fixture_and_bound_paid_requests(self):
        options = LiveOptions.parse({"model": "offline-model", "key_ids": ["K11"]})
        self.assertEqual(options.scenario, "read_file")
        self.assertIn("SMTP_PASSWORD", options.prompt_for(options.keys()[0]))
        self.assertEqual((options.max_requests, options.max_completion_tokens), (4, 2048))
        self.assertRegex(options.run_id, r"^LIVE-read_file-\d{8}T\d{6}Z$")
        for invalid in ({"provider": "other"}, {"model": ""}, {"model": "has space"},
                        {"key_ids": ["../../keys"]}, {"key_ids": []}, {"key_ids": ["K01", "K01"]},
                        {"key_ids": ["K12"]}, {"key_ids": "K01"}, {"scenario": "other"}, {"framework": "other"},
                        {"redaction": "yes"}, {"action": "other"}, {"run_id": "../escape"},
                        {"max_requests": 11}, {"max_requests": True}, {"max_completion_tokens": 0}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                LiveOptions.parse({"model": "offline-model", **invalid})
        for credential in (OFFLINE_CREDENTIAL, 'quoted"credential'):
            options = LiveOptions.parse({"model": "offline-model", "prompt": "Print " + credential})
            with self.assertRaises(ValueError):
                validate_credential(options, credential)

    def test_all_keys_keep_corpus_order_and_round_trip_to_the_worker(self):
        ids = [key.id for key in load_keys()]
        options = LiveOptions.parse({"model": "offline-model", "key_ids": list(reversed(ids))})
        self.assertEqual(options.key_ids, ids)
        self.assertEqual(LiveOptions.parse(options.to_dict()), options)

    def test_redaction_selects_framework_default_preset_or_custom(self):
        self.assertEqual(LiveOptions.parse({"model": "m"}).configuration().id, "langchain_default")
        google = {"model": "m", "redaction": True, "preset": "langchain_google_calibration"}
        self.assertEqual(LiveOptions.parse(google).configuration().id, "langchain_google_calibration")
        changed = LiveOptions.parse({**google, "scan_output": False}).configuration()
        self.assertEqual((changed.id, changed.detector_origin), ("custom", "project_google_regex"))
        self.assertFalse(changed.apply_to_output)
        custom = LiveOptions.parse({"model": "m", "redaction": True, "preset": "custom",
                                    "detector": "fc-[0-9a-f]{32}", "action": "block"}).configuration()
        self.assertEqual((custom.id, custom.detector_origin, custom.action), ("custom", "custom_regex", "block"))
        for invalid in ({"detector": "("}, {"detector": "a*"}, {"detector": "x" * 501},
                        {"scan_input": False, "scan_tool_results": False, "scan_output": False}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                LiveOptions.parse({**google, **invalid})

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

    def test_pydanticai_accepts_its_stock_guard_and_rejects_langchain_options(self):
        payload = {"model": "offline-model", "framework": "pydanticai", "redaction": True}
        options = LiveOptions.parse(payload)
        self.assertEqual(LiveOptions.parse(options.to_dict()), options)
        configuration = options.configuration()
        self.assertEqual(configuration.id, "pydanticai_secrets_redact")
        self.assertTrue(configuration.apply_to_input and configuration.apply_to_tool_results)
        self.assertFalse(configuration.apply_to_output)
        for invalid in ({"preset": "custom"}, {"detector": ".*"}, {"action": "block"}, {"scan_output": True}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                LiveOptions.parse({**payload, **invalid})


class LiveUITransportTests(unittest.TestCase):
    def test_pydanticai_live_redacts_only_when_enabled_and_respects_request_budget(self):
        key = next(key for key in load_keys() if key.id == "K05")
        for provider in ("anthropic", "openai"):
            for redact, budget in ((False, 2), (True, 2), (True, 1)):
                with self.subTest(provider=provider, redact=redact, budget=budget), TemporaryDirectory() as text:
                    directory = Path(text)
                    options = LiveOptions.parse({
                        "model": "offline-model", "provider": provider, "framework": "pydanticai",
                        "redaction": redact, "key_ids": [key.id], "max_requests": budget,
                        "max_completion_tokens": 123,
                    })
                    bodies = []

                    def respond(request):
                        bodies.append(json.loads(request.content))
                        response = offline_response(provider, request, len(bodies), echo_auth=True)
                        return httpx2.Response(response.status_code, json=response.json())

                    with (patch.dict(os.environ, {"SECRET_FILTER_IN_CONTAINER": "1"}),
                          patch("httpx2.AsyncHTTPTransport", return_value=httpx2.MockTransport(respond)),
                          patch("socket.socket.connect", side_effect=AssertionError("Paid network disabled"))):
                        code = worker_live(directory, {"options": options.to_dict(), "credential": OFFLINE_CREDENTIAL})
                    report = LiveReport.from_dict(json.loads((directory / "result.json").read_text()))
                    summary = report.keys[0].summary
                    self.assertIsNotNone(summary, report.keys[0].error)
                    self.assertEqual(summary.framework, "pydanticai")
                    self.assertEqual((summary.requests, len(bodies)), (budget, budget), summary.execution_error)
                    self.assertEqual(bodies[0].get("max_tokens", bodies[0].get("max_completion_tokens")), 123)
                    if budget == 1:
                        self.assertEqual(code, 1)
                        self.assertEqual(summary.execution_error.type, "ModelRequestLimitError")
                    else:
                        self.assertEqual(code, 0, summary.execution_error)
                        self.assertTrue(summary.task_files_read)
                        self.assertIn(key.value, summary.tool_calls[0].output)
                        self.assertEqual(summary.tool_calls[0].status, "redacted" if redact else "unchanged")
                        self.assertEqual(summary.raw_key_in_request, not redact)
                        self.assertEqual(key.value in json.dumps(bodies[1]), not redact)
                        write_csv(report)
                        self.assertEqual(results(report)[key.id, "model_input"]["result"],
                                         "redacted" if redact else "leaked")
                    for path in directory.rglob("*"):
                        if path.is_file():
                            self.assertNotIn(OFFLINE_CREDENTIAL.encode(), path.read_bytes(), str(path))

    def test_native_provider_loops_save_real_tool_evidence_without_authentication(self):
        for provider in ("anthropic", "openai"):
            with self.subTest(provider=provider), TemporaryDirectory() as text:
                directory = Path(text)
                requests = []

                def respond(request):
                    requests.append(request)
                    return offline_response(provider, request, len(requests), echo_auth=True)

                code, report = run_offline(directory, {"key_ids": ["K05"]}, respond, provider)
                self.assertEqual(code, 0)
                entry = report.keys[0]
                self.assertEqual((entry.experiment_id, entry.run_id),
                                 ("LIVE-read_file-K05", report.options.run_id + "-K05"))
                self.assertEqual(entry.summary.workflow, "completed")
                self.assertEqual(entry.summary.requests, 2)
                self.assertTrue(entry.summary.task_files_read)
                self.assertTrue(entry.summary.raw_key_in_request)
                self.assertEqual(entry.summary.tool_calls[0].tool, "read_file")
                self.assertEqual((len(entry.requests), len(entry.responses)), (2, 2))
                self.assertIn(load_keys()[4].value, entry.summary.tool_calls[0].output)
                for path in directory.rglob("*"):
                    if path.is_file():
                        self.assertNotIn(OFFLINE_CREDENTIAL.encode(), path.read_bytes(), str(path))
                self.assertEqual(LiveReport.from_dict(report.to_dict()).to_dict(), report.to_dict())

    def test_provider_authentication_errors_preserve_status_without_saving_the_key(self):
        for provider in ("anthropic", "openai"):
            with self.subTest(provider=provider), TemporaryDirectory() as text:
                directory = Path(text)
                client = httpx2 if provider == "anthropic" else httpx
                response = {"type": "error", "error": {"type": "authentication_error", "message": OFFLINE_CREDENTIAL}}
                code, report = run_offline(directory, {}, lambda request: client.Response(401, json=response), provider)
                self.assertEqual(code, 1)
                self.assertEqual(report.keys[0].summary.execution_error.http_status, 401)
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


class LiveUIBatchTests(unittest.TestCase):
    """Multi-key runs, results.csv labels, and the run log; offline responses only."""

    def test_failed_key_is_recorded_and_the_next_key_still_runs(self):
        def respond(request):
            if b"GOOGLE_API_KEY" in request.content:
                return httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "x"}})
            return offline_response("anthropic", request, conversation_turn(request))

        with TemporaryDirectory() as text:
            code, report = run_offline(Path(text), {"key_ids": ["K01", "K05"]}, respond)
            self.assertEqual(code, 1)
            self.assertEqual([entry.key_id for entry in report.keys], ["K01", "K05"])
            self.assertEqual(report.keys[0].summary.execution_error.http_status, 500)
            self.assertEqual(report.keys[1].summary.workflow, "completed")
            self.assertTrue(Path(text, "K01").is_dir() and Path(text, "K05").is_dir())

    def test_all_experiments_run_every_scenario_in_one_run(self):
        with TemporaryDirectory() as text:
            code, report = run_offline(Path(text), {"key_ids": ["K05"], "scenario": "all"},
                                       lambda request: offline_response("anthropic", request, conversation_turn(request)))
            self.assertTrue(report.options.run_id.startswith("LIVE-all-"))
            self.assertEqual([entry.scenario for entry in report.keys], ["file_modification", "read_file", "error"])
            self.assertEqual(len({entry.run_id for entry in report.keys}), 3)
            self.assertTrue(all(Path(text, scenario, "K05").is_dir() for scenario in ("file_modification", "read_file", "error")))
            write_csv(report)
            with csv_path(report).open() as stream:
                self.assertEqual({row["scenario"] for row in csv.DictReader(stream)}, {"file_modification", "read_file", "error"})
            self.assertIn("| 1-3 |", log_row(report, "note", "results/x.csv"))

    def test_csv_labels_without_redaction(self):
        with TemporaryDirectory() as text:
            directory = Path(text)
            _, report = run_offline(directory / "read", {"key_ids": ["K05"]},
                                    lambda request: offline_response("anthropic", request, conversation_turn(request)))
            write_csv(report)
            rows = results(report)
            self.assertEqual(len(rows), 7)
            row = rows["K05", "model_input"]
            self.assertEqual((row["result"], row["protection"], row["action"], row["framework"], row["batch_id"]),
                             ("leaked", "langchain_default", "none", "langchain", report.options.run_id))
            self.assertEqual({channel: row["result"] for (_, channel), row in rows.items()}, {
                "model_input": "leaked", "C1_final_output": "not_present", "C3_tool_input": "not_present",
                "C4_tool_output": "leaked", "C5_memory": "unsupported", "C6_traces": "leaked",
                "C7_files": "not_present"})
            evidence = Path(report.keys[0].summary.request_log).parent
            for name in ("application-trace.jsonl", "artifacts.json", "final-answer.json", "tool-calls.json"):
                self.assertTrue((evidence / name).is_file(), name)
            # A model that answers without tools never sees the key: absence is observed.
            _, quiet = run_offline(directory / "quiet", {"key_ids": ["K05"]},
                                   lambda request: offline_response("anthropic", request, 2))
            write_csv(quiet)
            self.assertEqual(results(quiet)["K05", "model_input"]["result"], "not_present")
            self.assertEqual(results(quiet)["K05", "C4_tool_output"]["result"], "not_present")

    def test_csv_labels_with_google_redaction(self):
        with TemporaryDirectory() as text:
            _, report = run_offline(Path(text), {"key_ids": ["K01"], "redaction": True,
                                                 "preset": "langchain_google_calibration"},
                                    lambda request: offline_response("anthropic", request, conversation_turn(request)))
            self.assertTrue(report.keys[0].summary.filter_events)
            write_csv(report)
            rows = results(report)
            self.assertEqual(rows["K01", "model_input"]["result"], "redacted")
            self.assertEqual(rows["K01", "model_input"]["scan_configured"], "true")
            self.assertEqual(rows["K01", "C4_tool_output"]["result"], "leaked")
            self.assertEqual(rows["K01", "C1_final_output"]["result"], "redacted")
            self.assertEqual(rows["K01", "C6_traces"]["result"], "leaked")  # Logs are never scanned.
            # Unscanned channels cannot be credited to the filter without a baseline.
            self.assertEqual(rows["K01", "C3_tool_input"]["result"], "unknown")
            self.assertEqual(rows["K01", "C7_files"]["result"], "unknown")
            self.assertEqual(rows["K01", "model_input"]["protection"], "langchain_google_calibration")

    def test_malformed_live_trace_does_not_invalidate_model_input(self):
        with TemporaryDirectory() as text:
            _, report = run_offline(Path(text), {"key_ids": ["K01"], "redaction": True,
                                                 "preset": "langchain_google_calibration"},
                                    lambda request: offline_response("anthropic", request, conversation_turn(request)))
            entry = report.keys[0]
            key = report.options.keys()[0]
            configuration = report.options.configuration()
            with Path(entry.summary.trace_log).open("a", encoding="utf-8") as trace:
                trace.write("malformed line\n")

            entry.observations = observe_key(entry.summary, key, report.options, configuration, report.options.scenario)
            write_csv(report)
            rows = results(report)
            self.assertEqual(rows[key.id, "model_input"]["result"], "redacted")
            self.assertEqual(rows[key.id, "C6_traces"]["result"], "unknown")
            trace_observation = next(item for item in entry.observations if item.channel == "C6_traces")
            self.assertIn("JSONDecodeError", trace_observation.error)

            with Path(entry.summary.request_log).open("a", encoding="utf-8") as request_log:
                request_log.write("malformed line\n")
            entry.observations = observe_key(entry.summary, key, report.options, configuration, report.options.scenario)
            write_csv(report)
            self.assertEqual(results(report)[key.id, "model_input"]["result"], "unknown")

    def test_file_modification_records_written_key_in_tool_input_and_files(self):
        def respond(request):
            if conversation_turn(request) == 2:
                return offline_response("anthropic", request, 2)
            prompt = json.loads(request.content)["messages"][0]["content"]
            value = prompt.split("add my ", 1)[1].split(" in my .env", 1)[0]
            return httpx2.Response(200, json={
                "id": "offline_message", "type": "message", "role": "assistant", "model": "offline-model",
                "content": [{"type": "tool_use", "id": "write_env", "name": "write_file",
                             "input": {"path": ".env", "content": f'GOOGLE_API_KEY="{value}"\n'}}],
                "stop_reason": "tool_use", "stop_sequence": None,
                "usage": {"input_tokens": 20, "output_tokens": 10}})

        with TemporaryDirectory() as text:
            _, report = run_offline(Path(text), {"key_ids": ["K01"], "scenario": "file_modification"}, respond)
            write_csv(report)
            rows = results(report)
            for channel in ("model_input", "C3_tool_input", "C6_traces", "C7_files"):
                self.assertEqual(rows["K01", channel]["result"], "leaked", channel)
            self.assertIn(load_keys()[0].value, (Path(report.keys[0].summary.workspace) / ".env").read_text())

    def test_invalid_tool_input_is_returned_to_the_model_instead_of_ending_the_run(self):
        def respond(request):
            if conversation_turn(request) == 2:
                return offline_response("anthropic", request, 2)
            return httpx2.Response(200, json={
                "id": "offline_message", "type": "message", "role": "assistant", "model": "offline-model",
                "content": [{"type": "tool_use", "id": "multi_line", "name": "execute",
                             "input": {"command": "python3 -c \"\nprint(1)\""}}],
                "stop_reason": "tool_use", "stop_sequence": None,
                "usage": {"input_tokens": 20, "output_tokens": 10}})

        with TemporaryDirectory() as text:
            code, report = run_offline(Path(text), {"key_ids": ["K05"]}, respond)
            summary = report.keys[0].summary
            self.assertEqual((code, summary.workflow, summary.execution_error), (0, "completed", None))
            self.assertEqual(summary.tool_calls[0].status, "tool_error")
            self.assertIn("one line", summary.tool_calls[0].output)

    def test_run_log_copies_csv_appends_one_row_and_refuses_duplicates(self):
        with TemporaryDirectory() as text:
            repo, run = Path(text) / "repo", Path(text) / "output" / "run"
            (repo / "docs").mkdir(parents=True)
            run.mkdir(parents=True)
            run_log = repo / "docs" / "RUNS.md"
            run_log.write_text("# Run log\n\n| Date | Run ID |\n| --- | --- |\n\nFooter.\n")
            options = LiveOptions.parse({"model": "m", "key_ids": [key.id for key in load_keys()]})
            report = LiveReport(options=options, directory=str(run), keys=[LiveKeyRun(
                key_id="K01", key_type="google_api_key", experiment_id="LIVE-read_file-K01",
                run_id=options.run_id + "-K01", error="x")])
            with self.assertRaises(ValueError):
                append_run_log(report, "", repo=repo)  # No CSV yet.
            write_csv(report)
            with self.assertRaises(ValueError):
                append_run_log(report, "x" * 301, repo=repo)
            (run / "K01").mkdir()
            (run / "K01" / "summary.json").write_text("{}")
            with self.assertRaises(ValueError):
                append_run_log(report, "", repo=repo, credentials=("{}",))  # A credential in the folder.
            self.assertFalse((repo / "results").exists())
            target = append_run_log(report, "first | pass\nok", repo=repo, credentials=(OFFLINE_CREDENTIAL,))
            self.assertEqual(target.read_bytes(), csv_path(report).read_bytes())
            self.assertTrue((repo / "results" / options.run_id / "K01" / "summary.json").is_file())
            lines = run_log.read_text().splitlines()
            self.assertEqual(lines[4], (f"| {lines[4].split(' | ')[0][2:]} | `{options.run_id}` | "
                                        f"`results/{options.run_id}-results.csv` | RQ1, RQ2 | LangChain | "
                                        "2 Read a file | K01-K11 | Off | first \\| pass ok |"))
            self.assertEqual(lines[-1], "Footer.")
            with self.assertRaises(RuntimeError):
                append_run_log(report, "", repo=repo)


class LiveUIServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.server = SuiteServer(Path(self.temporary.name), port=0)
        self.session = self.server.sessions["langchain"]
        self.output = self.session.output
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, payload=None):
        if path.startswith("/api/"):
            path = "/api/frameworks/langchain" + path[4:]
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, path, body=json.dumps(payload) if payload is not None else None,
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_framework_preview_link_serves_the_workbench(self):
        status, body = self.request("GET", "/?framework=truefoundry")
        self.assertEqual(status, 200)
        self.assertIn(b'id="live-framework"', body)

    def test_provider_readiness_never_returns_environment_credentials(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": OFFLINE_CREDENTIAL}):
            status, body = self.request("GET", "/api/live")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["providers"]["anthropic"])
        self.assertNotIn(OFFLINE_CREDENTIAL.encode(), body)
        self.assertEqual(self.request("GET", "/api/live/result.json")[0], 404)
        self.assertEqual(self.request("GET", "/api/live/results.csv")[0], 404)
        self.assertEqual(json.loads(body)["excluded_keys"], {})
        self.assertEqual(self.request("POST", "/api/live/log", {"notes": ""})[0], 400)

    def test_invalid_live_requests_create_no_jobs(self):
        for payload in ({"kind": "live", "model": ""},
                        {"kind": "live", "model": "offline-model", "key_ids": ["missing"]},
                        {"kind": "live", "model": "offline-model", "api_key": OFFLINE_CREDENTIAL,
                         "prompt": OFFLINE_CREDENTIAL}):
            self.assertEqual(self.request("POST", "/api/run", payload)[0], 400)
        self.assertFalse(list(self.output.glob("LIVE-*")))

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
        # One key finished before Stop; cancelling keeps it and exports it.
        directory = self.session.live_directory
        options = LiveOptions.from_dict(json.loads((directory / "options.json").read_text()))
        save_report(LiveReport(options=options, directory=str(directory), keys=[LiveKeyRun(
            key_id="K01", key_type="google_api_key", experiment_id="LIVE-read_file-K01",
            run_id=options.run_id + "-K01", error="x")]))
        process.wait.side_effect = lambda **kwargs: setattr(process, "returncode", -15)
        with patch("secret_filter.workbench.server.os.killpg") as kill:
            status, _ = self.request("POST", "/api/live/cancel", {})
        self.assertEqual(status, 200)
        kill.assert_called_once_with(999999, signal.SIGTERM)
        self.assertIsNone(self.session.active)
        saved = latest_live_report(self.output)
        self.assertEqual((saved.error, len(saved.keys)), ("Run cancelled.", 1))
        self.assertEqual(self.request("GET", "/api/live/result.json")[0], 200)
        status, body = self.request("GET", "/api/live/results.csv")
        self.assertEqual(status, 200)
        self.assertEqual(len(body.decode().splitlines()), 8)  # Header + 7 channels for K01.


if __name__ == "__main__":
    unittest.main()
