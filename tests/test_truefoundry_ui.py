"""Browser gateway launch checks layered on the core TrueFoundry transport tests."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tests.test_truefoundry import offline_gateway


class TrueFoundryBrowserTests(unittest.TestCase):
    def test_single_experiment_and_key_never_expand_to_the_full_matrix(self):
        from secret_filter.workbench.gateway import worker_gateway

        for scenario in ("file_modification", "read_file", "error"):
            with self.subTest(scenario=scenario), TemporaryDirectory() as text, patch(
                    "secret_filter.workbench.gateway.inside_container", return_value=True), patch(
                    "secret_filter.workbench.gateway.run_audit", return_value={"passed": True}) as run:
                options = {"base_url": "https://example.invalid/api/llm", "key_ids": ["K01"],
                           "scenario": scenario}
                worker_gateway(Path(text), {"options": options, "credential": "auth-secret"})
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.kwargs["scenarios"], [scenario])
                self.assertEqual(run.call_args.kwargs["key_ids"], ["K01"])
                self.assertIsNotNone(run.call_args.kwargs["gateway"])

    def test_worker_uses_paired_audit_and_keeps_auth_out_of_evidence(self):
        from secret_filter.workbench.gateway import worker_gateway

        with TemporaryDirectory() as text, offline_gateway() as gateway:
            output = Path(text)
            payload = {"base_url": gateway.base_url, "control_model": gateway.control_model,
                       "redact_model": gateway.redact_model, "mock_port": gateway.mock_port,
                       "key_ids": ["K01"], "scenario": "read_file"}
            with patch("secret_filter.workbench.gateway.inside_container", return_value=True):
                code = worker_gateway(output, {"options": payload, "credential": gateway.api_key})
            report = json.loads((output / "result.json").read_text())
            self.assertEqual((code, report["run_count"], report["passed"]), (0, 3, True))
            self.assertEqual({row["framework"] for row in report["results"]}, {"langchain", "truefoundry"})
            self.assertTrue(all(gateway.api_key not in path.read_text()
                                for path in output.rglob("*") if path.is_file()))

    def test_browser_all_experiments_runs_all_three_tasks(self):
        from secret_filter.workbench.gateway import worker_gateway

        payload = {"base_url": "https://example.invalid/api/llm", "control_model": "control/model",
                   "redact_model": "redact/model", "mock_port": 18099, "key_ids": ["K06"],
                   "scenario": "all"}
        with TemporaryDirectory() as text, patch(
                "secret_filter.workbench.gateway.inside_container", return_value=True), patch(
                "secret_filter.workbench.gateway.run_audit", return_value={"passed": True}) as run:
            self.assertEqual(worker_gateway(Path(text), {"options": payload, "credential": "auth-secret"}), 0)
            self.assertEqual(run.call_args.kwargs["scenarios"], ["file_modification", "read_file", "error"])
            self.assertEqual(run.call_args.kwargs["key_ids"], ["K06"])

    def test_validation_and_container_stdin(self):
        from secret_filter.workbench.gateway import GatewayOptions, worker_gateway

        payload = {"base_url": "https://example.invalid/api/llm", "control_model": "control/model",
                   "redact_model": "redact/model", "mock_port": 18099, "key_ids": ["K05"],
                   "scenario": "error"}
        for changes in ({"mock_port": True}, {"mock_port": 0}, {"base_url": "http://example.com"},
                        {"key_ids": ["K99"]}, {"key_ids": ["K05", "K05"]},
                        {"redact_model": "control/model"}, {"base_url": "https://auth-secret.example.com"}):
            with self.assertRaises(ValueError):
                GatewayOptions.parse({**payload, **changes}, "auth-secret")
        with TemporaryDirectory() as text, patch(
                "secret_filter.workbench.gateway.inside_container", return_value=False), patch(
                "secret_filter.workbench.gateway.run_in_container", return_value=0) as run:
            self.assertEqual(worker_gateway(Path(text), {"options": payload, "credential": "auth-secret"}), 0)
            self.assertEqual(run.call_args.kwargs["mock_port"], 18099)
            self.assertEqual(run.call_args.kwargs["environment"], {})
            self.assertNotIn("auth-secret", str(run.call_args.args))
            self.assertEqual(json.loads(run.call_args.kwargs["input_text"])["credential"], "auth-secret")

    def test_server_launch_and_readiness_keep_auth_private(self):
        import io
        import os
        from secret_filter.workbench.server import SuiteServer

        class Input(io.StringIO):
            def close(self):
                self.received = self.getvalue()
                super().close()

        pipe = Input()
        process = Mock(stdin=pipe, returncode=None)
        process.poll.return_value = None
        payload = {"base_url": "https://example.invalid/api/llm", "control_model": "control/model",
                   "redact_model": "redact/model", "mock_port": 18099, "key_ids": ["K05"]}
        with TemporaryDirectory() as text:
            server = SuiteServer(Path(text), port=0)
            session = server.sessions["truefoundry"]
            try:
                with patch.dict(os.environ, {"TRUEFOUNDRY_API_KEY": "auth-secret", "SECRET_FILTER_EXTERNAL_GATEWAY": "1"}), patch(
                        "secret_filter.workbench.server.subprocess.Popen", return_value=process) as launch:
                    self.assertIn("truefoundry", session.live_state().frameworks)
                    state = session.live_state().to_dict()
                    self.assertTrue(state["gateway"]["credential_configured"])
                    self.assertNotIn("auth-secret", json.dumps(state))
                    session.start_gateway(payload)
                self.assertEqual(session.active.kind, "truefoundry")
                self.assertNotIn("auth-secret", str(launch.call_args))
                self.assertEqual(json.loads(pipe.received)["credential"], "auth-secret")
                self.assertTrue(all("auth-secret" not in p.read_text()
                                    for p in Path(text).rglob("*") if p.is_file()))
                session.active.stream.close()
                session.active = None
            finally:
                server.server_close()


if __name__ == "__main__":
    unittest.main()
