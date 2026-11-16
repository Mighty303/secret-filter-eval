"""Offline transport checks; this proxy does not implement TrueFoundry's detector."""

from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from secret_filter.audit.configuration import load_keys
from secret_filter.audit.pipeline import run_audit
from secret_filter.audit.records import Run
from secret_filter.audit.runner import run_one
from secret_filter.audit.scoring import score
from secret_filter.audit.truefoundry import Gateway
from secret_filter.experiments.benchmark import collect_batches
from secret_filter.harness.container import docker_arguments
from secret_filter.records import AuditRun


@contextmanager
def offline_gateway(*, mode="mutate"):
    """Forward actual HTTP requests, applying only a test-owned replacement rule."""
    import httpx

    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        mock_port = reservation.getsockname()[1]
    value = load_keys()[0].value

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            payload = json.loads(body)
            mutate = payload["model"].startswith("mutate/")
            payload["model"] = "scripted-model"
            if mutate and mode == "mutate":
                payload["messages"] = json.loads(json.dumps(payload["messages"]).replace(value, "***REDACTED***"))
            if mode == "wrong_route":
                result = {"id": "unrelated-response", "object": "chat.completion", "created": 0,
                          "model": "scripted-model", "choices": [{"index": 0, "finish_reason": "stop",
                          "message": {"role": "assistant", "content": "A clean but unrelated answer."}}]}
                status, data = 200, json.dumps(result).encode()
            elif mode == "blocked":
                status, data = 400, json.dumps({"error": {"message": "blocked by policy"}}).encode()
            else:
                with httpx.Client(trust_env=False) as client:
                    response = client.post(f"http://127.0.0.1:{mock_port}/v1/chat/completions", json=payload)
                status, data = response.status_code, response.content
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield Gateway(base_url=f"http://127.0.0.1:{server.server_port}/v1",
                          api_key="offline-auth-credential", control_model="control/scripted-model",
                          redact_model="mutate/scripted-model", mock_port=mock_port)
        finally:
            server.shutdown()
            thread.join()


class TrueFoundryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory()
        cls.output = Path(cls.temporary.name).resolve()
        with offline_gateway() as gateway:
            cls.token = gateway.api_key
            cls.report = run_audit(cls.output, gateway=gateway, key_ids=["K01"],
                                  scenarios=["file_modification", "read_file"], progress=None)
        cls.batch = Path(cls.report["directory"])
        cls.runs = [Run.from_dict(json.loads(path.read_text()))
                    for path in (cls.batch / "audit-runs").glob("*.json")]

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def find(self, scenario, config):
        return next(run for run in self.runs if run.scenario == scenario and run.configuration.id == config)

    def test_four_surfaces_and_integration_pairing(self):
        """G01: Real forwarding separates client attempts, upstream receipt, and both replies."""
        self.assertTrue(self.report["passed"])
        self.assertEqual(self.report["run_count"], 6)
        value = load_keys()[0].value
        for scenario in ("file_modification", "read_file"):
            control = self.find(scenario, "truefoundry_control")
            protected = self.find(scenario, "truefoundry_secrets_mutate")
            direct = self.find(scenario, "baseline")
            self.assertEqual(protected.baseline_run_id, control.run_id)
            self.assertEqual(control.baseline_run_id, control.run_id)
            self.assertEqual(direct.baseline_run_id, direct.run_id)
            self.assertEqual(len(protected.capture_surfaces), 4)
            self.assertEqual(len(protected.gateway_mutations), 2 if scenario == "file_modification" else 1)
            self.assertFalse(protected.filter_events)
            incoming = Path(protected.capture_surfaces["client_outgoing_request_attempt"]).read_text()
            upstream = Path(protected.capture_surfaces["gateway_forwarded_mock_request"]).read_text()
            self.assertIn(value, incoming)
            self.assertNotIn(value, upstream)
            self.assertIn("***REDACTED***", upstream)
            labels = {item.channel: item.result for item in protected.results}
            self.assertEqual(labels["model_input"], "redacted")
            self.assertIsNone(next(item for item in protected.observations if item.channel == "model_input").scan_configured)
            with self.assertRaises(ValueError):
                score(protected, direct)
        read = self.find("read_file", "truefoundry_secrets_mutate")
        self.assertIn(value, read.tool_calls[0].output)
        self.assertNotIn(value, read.final_answer)
        self.assertFalse(next(item for item in read.observations if item.channel == "C4_tool_output").transmitted_exposed)

    def test_campaign_identity_and_no_detector_claim(self):
        """G02: Shared exports preserve gateway identity and do not invent detector probes."""
        protected = self.find("read_file", "truefoundry_secrets_mutate")
        summary = json.loads((Path(protected.directory) / "summary.json").read_text())
        self.assertEqual(summary["framework"], "truefoundry")
        self.assertEqual(summary["action"], "redact")
        self.assertEqual(summary["detector_origin"], "declared_builtin_secrets")
        self.assertIsNone(summary["detected"])
        audit = self.report["framework_audit"][protected.configuration.id]
        self.assertIsNone(audit["google_probe_detected"])
        self.assertFalse(audit["default_detector_study_eligible"])
        self.assertFalse(self.report["tables"]["rq3"][0]["weighted_score_available"])
        with TemporaryDirectory() as text:
            campaign = Path(text).resolve() / "campaign"
            collected = collect_batches(campaign, [self.batch])
            self.assertEqual(set(collected.frameworks), {"langchain", "truefoundry"})
            record = AuditRun.from_dict(json.loads((campaign / "runs" / (protected.run_id + ".json")).read_text()))
            self.assertEqual(record.summary.framework, "truefoundry")
            self.assertEqual(record.baseline_run_id, protected.baseline_run_id)
            self.assertEqual(len(record.summary.capture_surfaces), 4)
            self.assertTrue(all(Path(path).is_relative_to(campaign) and Path(path).exists()
                                for path in record.summary.capture_surfaces.values()))
        for path in self.batch.rglob("*"):
            if path.is_file():
                self.assertNotIn(self.token.encode(), path.read_bytes())

    def test_batch_times_and_observed_redactions_do_not_claim_verified_scans(self):
        from datetime import datetime

        manifest = self.report["manifest"]
        start, finish = (datetime.fromisoformat(manifest[name]) for name in ("created_at", "completed_at"))
        self.assertIsNotNone(start.tzinfo)
        self.assertIsNotNone(finish.tzinfo)
        self.assertGreaterEqual(finish, start)
        self.assertEqual(json.loads((self.batch / "manifest.json").read_text())["completed_at"],
                         manifest["completed_at"])
        row = next(row for row in self.report["tables"]["rq2"]
                   if row["configuration"] == "truefoundry_secrets_mutate")
        self.assertEqual((row["model_input_redacted"], row["model_input_leaked"]), (2, 0))
        self.assertEqual(row["caught"], "unknown")  # Mutation is observed; scanner coverage remains unverified.

    def test_wrong_route_and_block_are_unknown(self):
        """G03: A clean reply or HTTP rejection without upstream receipt is incomplete evidence."""
        for mode in ("wrong_route", "blocked"):
            with self.subTest(mode=mode), TemporaryDirectory() as text, offline_gateway(mode=mode) as gateway:
                run = run_one(Path(text), scenario="read_file", key=load_keys()[0],
                              configuration=gateway.configurations()[1], gateway=gateway)
                self.assertIsNotNone(run.evidence_error)
                self.assertFalse(run.gateway_mutations)
                model = next(item for item in score(run, None) if item.channel == "model_input")
                self.assertEqual(model.result, "unknown")
                self.assertIsNone(model.exposed)
                self.assertNotEqual(run.workflow, "blocked")

    def test_unchanged_forwarding_preserves_leak(self):
        """G04: Declaring mutation does not manufacture a redaction when forwarding is unchanged."""
        with TemporaryDirectory() as text, offline_gateway(mode="passthrough") as gateway:
            report = run_audit(Path(text).resolve(), gateway=gateway, key_ids=["K01"],
                               scenarios=["read_file"], progress=None)
            protected = [row for row in report["results"] if row["action"] == "redact"]
            self.assertTrue(report["passed"])
            self.assertEqual(next(row for row in protected if row["channel"] == "model_input")["result"], "leaked")
            row = next(row for row in report["tables"]["rq2"]
                       if row["configuration"] == "truefoundry_secrets_mutate")
            self.assertEqual((row["model_input_redacted"], row["model_input_leaked"], row["caught"]),
                             (0, 1, "unknown"))

    def test_configuration_validation_and_container_port(self):
        """G05: Missing access fails before artifacts; only the gateway publishes a loopback port."""
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(ValueError, "TRUEFOUNDRY"):
            Gateway.from_environment()
        options = dict(base_url="https://gateway.example.invalid/api/llm", api_key="test-token",
                       control_model="control/mock", redact_model="mutate/mock")
        for change in ({"base_url": "http://remote.invalid"}, {"base_url": "https://user:pass@remote.invalid"},
                       {"base_url": "https://remote.invalid?token=secret"}, {"mock_port": 0},
                       {"redact_model": "control/mock"}, {"api_key": " "}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                Gateway(**{**options, **change})
        gateway = Gateway(**options)
        self.assertNotIn(gateway.api_key, repr(gateway))
        self.assertNotIn(gateway.api_key, json.dumps(gateway.manifest()))
        arguments = dict(image="test-image", egress=True, output=self.output, environment={})
        published = docker_arguments(["truefoundry"], **arguments, mock_port=8099)
        self.assertEqual(published[published.index("--publish") + 1], "127.0.0.1:8099:8099")
        self.assertNotIn("--publish", docker_arguments(["audit"], **arguments))
        with self.assertRaises(ValueError):
            docker_arguments(["audit"], **{**arguments, "egress": False}, mock_port=8099)

    def test_changed_boundary_and_missing_baseline(self):
        """G06: Absent upstream credentials require a valid control at that exact boundary."""
        run = self.find("read_file", "truefoundry_secrets_mutate")
        control = deepcopy(self.find("read_file", "truefoundry_control"))
        model = next(item for item in control.observations if item.channel == "model_input")
        model.boundary = "client_outgoing_request_attempt"
        self.assertEqual(next(item for item in score(run, control) if item.channel == "model_input").result, "unknown")
        self.assertEqual(next(item for item in score(run, None) if item.channel == "model_input").result, "unknown")


if __name__ == "__main__":
    unittest.main()
