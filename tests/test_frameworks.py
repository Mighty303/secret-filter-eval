"""Framework boundaries cover routing, workers, state, storage, and downloads."""

from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from secret_filter.workbench.frameworks import FRAMEWORK_REGISTRY, Framework
from secret_filter.workbench.server import SuiteServer


class FrameworkIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name)
        publisher = patch("secret_filter.workbench.server.publish_saved_run", return_value={
            "published": True, "branch": "main", "commit": "verified-commit", "url": ""})
        publisher.start()
        self.addCleanup(publisher.stop)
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
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_shared_page_exposes_dropdown_and_framework_links_keep_the_same_page(self):
        code, _, body = self.request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b'id="live-framework"', body)
        self.assertNotIn(b"Choose a framework", body)
        for name in FRAMEWORK_REGISTRY:
            code, _, page = self.request("GET", f"/?framework={name}")
            self.assertEqual(code, 200)
            self.assertIn(f'"api": "/api/frameworks/{name}"'.encode(), page)
            self.assertNotIn(b"<!-- FRAMEWORK_CONFIG -->", page)
        code, headers, _ = self.request("GET", "/frameworks/truefoundry")
        self.assertEqual((code, headers["Location"]), (302, "/?framework=truefoundry"))
        code, _, page = self.request("GET", "/audit?framework=truefoundry&scenario=read_file")
        self.assertEqual(code, 200)
        self.assertIn(b'id="audit-framework"', page)

    def test_pydanticai_workbench_exposes_live_and_scripted_modes(self):
        status, _, page = self.request("GET", "/?framework=pydanticai")
        self.assertEqual(status, 200)
        self.assertIn(b'data-framework-mode="live"', page)
        session = self.server.sessions["pydanticai"]
        self.assertEqual((session.integration.run_kind, session.integration.audit_kind), ("live", "audit"))
        status, _, body = self.request("GET", "/api/frameworks/pydanticai/live")
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertEqual(set(state["providers"]), {"anthropic", "openai"})
        self.assertEqual([preset["id"] for preset in state["presets"]], ["pydanticai_secrets_redact"])

    def gateway_log_fixture(self):
        session = self.server.sessions["truefoundry"]
        session.repo = self.output / "research"
        directory = session.output / "audit-gateway-example"
        directory.mkdir()
        report = {"directory": str(directory), "manifest": {"scenarios": ["error"], "key_ids": ["K06"]},
                  "passed": True, "run_count": 3, "errors": [], "results": []}
        (directory / "result.csv").write_bytes(b"run_id,result\r\nexample,redacted\r\n")
        (directory / "report.json").write_text(json.dumps(report))
        (directory / "responses.jsonl").write_text('{"body":"observed evidence"}\n')
        (session.output / "truefoundry-result.json").write_text(json.dumps({"directory": str(directory)}))
        session.gateway_report = report
        return session, directory

    def test_gateway_log_api_copies_csv_and_evidence_and_persists_logged_state(self):
        session, directory = self.gateway_log_fixture()
        route = "/api/frameworks/truefoundry/truefoundry"
        self.assertFalse(json.loads(self.request("GET", route)[2])["logged"])
        payload = {"run_id": directory.name, "notes": "Gateway | café\nchecked"}
        code, _, body = self.request("POST", route + "/log", payload)
        self.assertEqual(code, 200)
        target = session.repo / json.loads(body)["path"]
        self.assertEqual(target.read_bytes(), (directory / "result.csv").read_bytes())
        archive = session.repo / "results" / directory.name
        self.assertEqual((archive / "responses.jsonl").read_bytes(), (directory / "responses.jsonl").read_bytes())
        run_log = (session.repo / "docs" / "RUNS.md").read_text()
        self.assertIn("| TrueFoundry | 3 Error handling | K06 | Paired control and redact | Gateway \\| café checked |", run_log)
        self.assertTrue(json.loads(self.request("GET", route)[2])["logged"])
        self.assertEqual(self.request("POST", route + "/log", payload)[0], 409)
        self.assertEqual((session.repo / "docs" / "RUNS.md").read_text(), run_log)
        with SuiteServer(self.output, port=0) as restored:
            restored_session = restored.sessions["truefoundry"]
            restored_session.repo = session.repo
            from secret_filter.workbench.run_log import run_logged
            self.assertTrue(run_logged(Path(restored_session.gateway_report["directory"]).name,
                                       session.repo / "docs" / "RUNS.md"))

    def test_gateway_log_api_rejects_wrong_framework_stale_and_active_runs(self):
        route = "/api/frameworks/truefoundry/truefoundry/log"
        self.assertEqual(self.request("POST", route, {})[0], 400)
        session, directory = self.gateway_log_fixture()
        self.assertEqual(self.request("POST", route, {"run_id": "older-run"})[0], 409)
        for notes in (None, 42, "x" * 301):
            self.assertEqual(self.request("POST", route, {"run_id": directory.name, "notes": notes})[0], 400)
        self.assertEqual(self.request("POST", "/api/frameworks/langchain/truefoundry/log", {})[0], 400)
        session.active = Mock(kind="truefoundry")
        with patch.object(session, "refresh"):
            self.assertEqual(self.request("POST", route, {"run_id": directory.name})[0], 409)
        session.active = None
        self.assertFalse(session.repo.exists())

    def test_gateway_run_cards_load_only_records_from_the_selected_report(self):
        session, directory = self.gateway_log_fixture()
        run_id = "A-" + "a" * 32
        session.gateway_report["results"] = [{"run_id": run_id}]
        (directory / "audit-runs").mkdir()
        record = {"run_id": run_id, "experiment_id": "AUD-error-K06", "workflow": "completed",
                  "final_answer": "Saved answer", "tool_calls": [{"tool": "execute", "arguments": {"command": "true"}, "output": ""}]}
        (directory / "audit-runs" / f"{run_id}.json").write_text(json.dumps(record))
        route = "/api/frameworks/truefoundry/truefoundry/run/"
        code, _, body = self.request("GET", route + run_id)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), record)
        self.assertEqual(self.request("GET", route + "A-" + "b" * 32)[0], 404)
        self.assertEqual(self.request("GET", route + "README.md")[0], 404)
        self.assertEqual(self.request("GET", "/api/frameworks/langchain/truefoundry/run/" + run_id)[0], 404)

    def test_unknown_unscoped_or_cross_framework_launches_start_no_workers(self):
        requests = [
            ("/api/run", {"kind": "audit"}, 404),
            ("/api/frameworks/unknown/run", {"kind": "audit"}, 404),
            ("/api/frameworks/langchain/run", {"kind": "truefoundry"}, 400),
            ("/api/frameworks/truefoundry/run", {"kind": "audit"}, 400),
            ("/api/frameworks/truefoundry/run", {"kind": "live", "model": "offline"}, 400),
            ("/api/frameworks/langchain/run", {"kind": "audit", "framework": "truefoundry"}, 400),
            ("/api/frameworks/langchain/run", {"kind": "openrouter"}, 400),
            ("/api/frameworks/openrouter/run", {"kind": "audit"}, 400),
        ]
        with patch("secret_filter.workbench.server.subprocess.Popen") as launch:
            for path, payload, expected in requests:
                with self.subTest(path=path, payload=payload):
                    self.assertEqual(self.request("POST", path, payload)[0], expected)
            launch.assert_not_called()
        self.assertFalse(any(session.active for session in self.server.sessions.values()))

    def test_status_and_workers_remain_independent_during_simultaneous_runs(self):
        processes = [Mock(returncode=None), Mock(returncode=None)]
        for process in processes:
            process.poll.return_value = None
        with patch("secret_filter.workbench.server.subprocess.Popen", side_effect=processes) as launch, patch(
                "secret_filter.workbench.server.check_connection"):
            self.assertEqual(self.request("POST", "/api/frameworks/langchain/run", {
                "kind": "audit", "scenario": "read_file", "key_ids": ["K06"]})[0], 202)
            state = json.loads(self.request("GET", "/api/frameworks/truefoundry/state")[2])
            self.assertIsNone(state["active"])
            self.assertEqual(self.request("POST", "/api/frameworks/truefoundry/run", {
                "kind": "truefoundry", "base_url": "https://example.invalid/api/llm",
                "api_key": "offline-auth", "scenario": "file_modification", "key_ids": ["K01"]})[0], 202)
        self.assertEqual(launch.call_count, 2)
        for name, kind in (("langchain", "audit"), ("truefoundry", "truefoundry")):
            session = self.server.sessions[name]
            self.assertEqual(session.active.kind, kind)
            self.assertTrue(session.active.directory.is_relative_to(self.output / "frameworks" / name))
            state = json.loads(self.request("GET", f"/api/frameworks/{name}/state")[2])
            self.assertEqual(state["active"]["kind"], kind)
            self.assertEqual(json.loads(self.request("GET", f"/api/frameworks/{name}/live")[2])["frameworks"],
                             {name: session.integration.label})
            session.active.stream.close()
            session.active = None

    def test_saved_reports_and_downloads_cannot_cross_framework_directories(self):
        for name, session in self.server.sessions.items():
            directory = session.output / "audit-example"
            directory.mkdir()
            report = {"directory": str(directory), "manifest": {"framework": name}, "passed": True}
            session.audit_report = report
            (directory / "result.csv").write_text(name + "\n")
            (directory / "report.json").write_text(json.dumps(report))
            (session.output / "audit-result.json").write_text(json.dumps({"directory": str(directory)}))
        for name in self.server.sessions:
            self.assertEqual(self.request("GET", f"/api/frameworks/{name}/audit/results.csv")[2],
                             (name + "\n").encode())
        with SuiteServer(self.output, port=0) as restored:
            for name, session in restored.sessions.items():
                self.assertEqual(session.audit_report["manifest"]["framework"], name)
        langchain = self.server.sessions["langchain"]
        langchain.audit_report = self.server.sessions["truefoundry"].audit_report
        self.assertEqual(self.request("GET", "/api/frameworks/langchain/audit/results.csv")[0], 404)
        self.assertEqual(self.request("GET", "/api/frameworks/langchain/truefoundry/results.csv")[0], 404)
        self.assertEqual(self.request("GET", "/api/frameworks/truefoundry/live/result.json")[0], 404)

    def test_openrouter_workbench_passes_selection_and_credentials_to_its_own_worker(self):
        route = "/api/frameworks/openrouter/run"
        payload = {"kind": "openrouter", "scenario": "all", "key_ids": ["K01", "K11"],
                   "model": "demo/tool-model", "provider": "demo",
                   "control_key": "sk-or-v1-control-demo", "protected_key": "sk-or-v1-protected-demo"}
        with patch("secret_filter.workbench.server.subprocess.Popen") as launch:
            launch.return_value.poll.return_value = None
            self.assertEqual(self.request("POST", route, {**payload, "protected_key": payload["control_key"]})[0], 400)
            launch.assert_not_called()
            self.assertEqual(self.request("POST", route, payload)[0], 202)
            session = self.server.sessions["openrouter"]
            job = session.active
            try:
                options = (job.directory / "audit-options.json").read_text()
                self.assertEqual(json.loads(options), {"key_ids": ["K01", "K11"],
                                                       "scenario": "all", "framework": "openrouter",
                                                       "model": "demo/tool-model", "provider": "demo"})
                for secret in (payload["control_key"], payload["protected_key"]):
                    self.assertNotIn(secret, options)
                    self.assertNotIn(secret, str(launch.call_args.args))
                    self.assertIn(secret, launch.return_value.stdin.write.call_args.args[0])
                self.assertIsNone(self.server.sessions["langchain"].active)
                self.assertIsNone(self.server.sessions["truefoundry"].active)
            finally:
                job.stream.close()
                session.active = None

    def test_openrouter_run_controls_are_served_on_experiments_and_audit(self):
        for path, form in (("/?framework=openrouter", "openrouter-form"),
                           ("/audit?framework=openrouter", "audit-form")):
            with self.subTest(path=path):
                status, _, page = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertIn(f'id="{form}"'.encode(), page)
                self.assertNotIn(b"<!-- OPENROUTER_FIELDS -->", page)
                self.assertIn(b'id="openrouter-model" name="model"', page)
                self.assertIn(b'id="openrouter-provider" name="provider"', page)
                for key in ("control", "protected"):
                    self.assertIn(
                        f'id="openrouter-{key}-key" name="{key}_key" required type="password"'.encode(), page)
                self.assertIn(b"All 3 experiments", page)
                self.assertIn(b"All 11 key formats", page)

    def test_openrouter_aiza_fixture_is_selectable_in_its_own_corpus(self):
        from secret_filter.audit.corpora import GOOGLE_AIZA_CORPUS

        catalog = json.loads(self.request("GET", "/api/frameworks/openrouter/key-corpora")[2])
        benchmark, calibration = catalog["corpora"]
        self.assertEqual(len(benchmark["fixtures"]), 11)
        self.assertEqual(calibration["id"], GOOGLE_AIZA_CORPUS)
        self.assertEqual([key["key_id"] for key in calibration["fixtures"]], ["CAL-GOOGLE-AIZA"])
        self.assertRegex(calibration["fixtures"][0]["value"], r"^AIza[A-Za-z0-9_-]{35}$")
        payload = {"kind": "openrouter", "scenario": "read_file", "key_ids": ["CAL-GOOGLE-AIZA"],
                   "model": "demo/tool-model", "provider": "demo",
                   "control_key": "sk-or-v1-control-demo", "protected_key": "sk-or-v1-protected-demo"}
        route = "/api/frameworks/openrouter/run"
        with patch("secret_filter.workbench.server.subprocess.Popen") as launch:
            self.assertEqual(self.request("POST", route, payload)[0], 400)
            launch.assert_not_called()
            self.assertEqual(self.request("POST", route, {**payload, "corpus": GOOGLE_AIZA_CORPUS})[0], 202)
            session = self.server.sessions["openrouter"]
            job = session.active
            try:
                options = json.loads((job.directory / "audit-options.json").read_text())
                self.assertEqual(options["corpus"], GOOGLE_AIZA_CORPUS)
                self.assertEqual(options["key_ids"], ["CAL-GOOGLE-AIZA"])
            finally:
                job.stream.close()
                session.active = None

    def test_new_registered_framework_gets_its_own_session_and_navigation(self):
        integration = Framework("future", "Future framework", "live", "live", "audit")
        with patch.dict(FRAMEWORK_REGISTRY, {"future": integration}), SuiteServer(self.output, port=0) as server:
            future = server.sessions["future"]
            self.assertEqual(future.output, self.output / "frameworks" / "future")
            self.assertIsNone(future.audit_report)
            self.assertIsNot(future.lock, server.sessions["langchain"].lock)
            with self.assertRaises(ValueError):
                future.start_gateway({})

    def test_legacy_results_are_imported_by_provenance_without_changing_originals(self):
        for name in ("langchain", "truefoundry"):
            source = self.output / ("old-" + name)
            source.mkdir()
            manifest = {"gateway": {}} if name == "truefoundry" else {"configurations": [{"framework": name}]}
            report = {"directory": str(source), "manifest": manifest, "passed": True}
            original = json.dumps(report)
            (source / "report.json").write_text(original)
            (source / "result.csv").write_text(name + "\n")
            pointer = "truefoundry-result.json" if name == "truefoundry" else "audit-result.json"
            (self.output / pointer).write_text(json.dumps({"directory": str(source)}))
        with SuiteServer(self.output, port=0) as restored:
            for name in ("langchain", "truefoundry"):
                session = restored.sessions[name]
                report = session.gateway_report if name == "truefoundry" else session.audit_report
                self.assertTrue(Path(report["directory"]).is_relative_to(session.output.resolve()))
                self.assertEqual((Path(report["directory"]) / "result.csv").read_text(), name + "\n")
                original = json.loads((self.output / ("old-" + name) / "report.json").read_text())
                self.assertEqual(original["directory"], str(self.output / ("old-" + name)))
            self.assertIsNone(restored.sessions["openrouter"].audit_report)
        with SuiteServer(self.output, port=0) as restarted:
            self.assertIn("gateway", restarted.sessions["truefoundry"].gateway_report["manifest"])

    def test_legacy_live_result_is_imported_into_its_framework(self):
        from secret_filter.workbench.live import LiveOptions, LiveReport, save_report

        source = self.output / "old-live"
        source.mkdir()
        report = LiveReport(options=LiveOptions.parse({"model": "offline"}), directory=str(source))
        save_report(report)
        (self.output / "live-result.json").write_text(json.dumps({"directory": str(source)}))
        with SuiteServer(self.output, port=0) as restored:
            self.assertTrue(Path(restored.sessions["langchain"].live_report.directory).is_relative_to(
                restored.sessions["langchain"].output.resolve()))
            self.assertIsNone(restored.sessions["truefoundry"].live_report)

    def test_unknown_worker_cannot_fall_through_to_a_baseline(self):
        from secret_filter.workbench.worker import worker

        with patch("secret_filter.workbench.worker.run_baseline") as run:
            with self.assertRaises(ValueError):
                worker(self.output, "unknown-framework", [])
            run.assert_not_called()

    def test_scripted_worker_selects_only_its_framework_configurations(self):
        from types import SimpleNamespace
        from secret_filter.workbench.worker import worker

        directory = self.output / "worker"
        directory.mkdir()
        (directory / "audit-options.json").write_text(json.dumps({
            "framework": "langchain", "key_ids": ["K06"], "scenario": "read_file"}))
        configs = [SimpleNamespace(id="langchain-only", framework="langchain"),
                   SimpleNamespace(id="other-framework", framework="other")]
        with patch("secret_filter.audit.configuration.configurations", return_value=configs), patch(
                "secret_filter.workbench.worker.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            with self.assertRaises(SystemExit):
                worker(directory, "audit", [])
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--configurations") + 1:command.index("--keys")], ["langchain-only"])

    def test_missing_framework_configurations_cannot_expand_to_all_configurations(self):
        from secret_filter.workbench.worker import worker

        directory = self.output / "unimplemented"
        directory.mkdir()
        (directory / "audit-options.json").write_text(json.dumps({"framework": "future"}))
        with patch.dict(FRAMEWORK_REGISTRY, {"future": Framework("future", "Future", "live", "live", "audit")}), patch(
                "secret_filter.workbench.worker.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "no implemented audit configurations"):
                worker(directory, "audit", [])
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
