"""Keep tool evidence visible in the browser workbench."""

from contextlib import ExitStack
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from secret_filter.experiments.samples import run_cases
from secret_filter.fixtures import CALIBRATION_VALUE
from secret_filter.harness.filters import REDACTION_PLACEHOLDER
from secret_filter.workbench.observation import ObservationCollector
from secret_filter.workbench.server import SuiteServer


class WorkbenchTests(unittest.TestCase):
    def test_command_panels_join_real_output_to_captured_requests(self):
        """W01: Compare real file-read output with captured none/block/redact requests."""
        collector = ObservationCollector()
        collector.active = "terminal-evidence"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            collector.install(stack)
            report = run_cases(Path(directory), experiment_type=2)
        self.assertTrue(report.passed)
        runs = collector.tool_runs("terminal-evidence")
        self.assertEqual(len(runs), 3)
        self.assertEqual([run.outputs[1].status for run in runs],
                         ["unchanged", "blocked", "redacted"])
        for run in runs:
            self.assertEqual([output.arguments["path"] for output in run.outputs],
                             ["config.py", ".env"])
            self.assertIn(CALIBRATION_VALUE, run.outputs[1].before)
        self.assertEqual(runs[0].outputs[1].before, runs[0].outputs[1].after)
        self.assertIsNone(runs[1].outputs[1].after)
        self.assertEqual(runs[2].outputs[1].after,
                         runs[2].outputs[1].before.replace(CALIBRATION_VALUE, REDACTION_PLACEHOLDER))


class WorkbenchDownloadTests(unittest.TestCase):
    def test_truefoundry_downloads_stay_separate_from_later_langchain_batches(self):
        directory = self.gateway.output / "audit-truefoundry"
        directory.mkdir()
        report = {"directory": str(directory), "manifest": {"gateway": {}}, "passed": True}
        (directory / "report.json").write_text(json.dumps(report))
        content = b"framework,result\ntruefoundry,redacted\n"
        (directory / "result.csv").write_bytes(content)
        self.gateway.gateway_report = report
        self.batch("audit-langchain")
        status = json.loads(self.get("/api/truefoundry")[2])
        self.assertFalse(status["active"])
        self.assertTrue(status["csv_available"])
        self.assertEqual(status["report"], report)
        code, headers, body = self.get("/api/truefoundry/results.csv")
        self.assertEqual((code, body), (200, content))
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="audit-truefoundry-results.csv"')
        code, headers, body = self.get("/api/truefoundry/result.json")
        self.assertEqual((code, json.loads(body)), (200, report))
        self.assertIn("attachment;", headers["Content-Disposition"])
        (self.gateway.output / "truefoundry-result.json").write_text(json.dumps({"directory": str(directory)}))
        with SuiteServer(self.root_output, port=0) as restored:
            self.assertEqual(restored.sessions["truefoundry"].gateway_report, report)

    def test_truefoundry_downloads_are_unavailable_before_a_result(self):
        self.batch("audit-langchain")
        for endpoint in ("results.csv", "result.json"):
            self.assertEqual(self.get("/api/truefoundry/" + endpoint)[0], 404)
        self.assertFalse(json.loads(self.get("/api/truefoundry")[2])["csv_available"])

    def test_gateway_completion_saves_its_pointer_and_failure_reports_an_error(self):
        payload = {"base_url": "https://example.invalid/api/llm", "key_ids": ["K01"],
                   "scenario": "file_modification", "api_key": "auth-secret"}
        for saved in (True, False):
            with self.subTest(saved=saved), patch(
                    "secret_filter.workbench.server.subprocess.Popen") as launch, patch(
                    "secret_filter.workbench.server.check_connection"):
                process = launch.return_value
                process.poll.return_value = None
                self.gateway.start_gateway(payload)
                self.assertEqual(self.gateway.active.kind, "truefoundry")
                self.assertFalse(json.loads(self.get("/api/truefoundry")[2])["csv_available"])
                directory = self.gateway.active.directory
                if saved:
                    report = {"directory": str(directory), "manifest": {"gateway": {}}, "passed": True}
                    (directory / "result.json").write_text(json.dumps(report))
                    (directory / "report.json").write_text(json.dumps(report))
                process.poll.return_value = 0 if saved else 1
                process.returncode = process.poll.return_value
                self.gateway.refresh()
                state = json.loads(self.get("/api/truefoundry")[2])
                self.assertFalse(state["active"])
                if saved:
                    self.assertEqual(state["report"], report)
                    self.assertEqual(json.loads((self.gateway.output / "truefoundry-result.json").read_text()),
                                     {"directory": str(directory)})
                else:
                    self.assertIsNone(state["report"])
                    self.assertIn("stopped before saving", state["error"])
                    self.assertEqual(self.get("/api/truefoundry/results.csv")[0], 404)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root_output = Path(self.temporary.name) / "output"
        self.server = SuiteServer(self.root_output, port=0)
        self.session = self.server.sessions["langchain"]
        self.gateway = self.server.sessions["truefoundry"]
        self.output = self.session.output
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def get(self, path):
        if path.startswith("/api/"):
            name = "truefoundry" if path.startswith("/api/truefoundry") else "langchain"
            path = f"/api/frameworks/{name}" + path[4:]
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def batch(self, name="audit-example"):
        directory = self.output / name
        directory.mkdir()
        self.session.audit_report = {"directory": str(directory)}
        return directory

    def test_download_preserves_saved_csv_and_attachment_headers(self):
        directory = self.batch()
        content = 'run_id,result,note\r\nexample,redacted,"quoted, café"\r\n'.encode()
        (directory / "result.csv").write_bytes(content)
        status, headers, body = self.get("/api/audit/results.csv")
        self.assertEqual(status, 200)
        self.assertEqual(body, content)
        self.assertEqual(headers["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="audit-example-results.csv"')
        self.assertEqual(int(headers["Content-Length"]), len(content))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertTrue(json.loads(self.get("/api/state")[2])["audit_csv_available"])
        self.assertTrue(json.loads(self.get("/api/audit")[2])["csv_available"])
        latest = self.batch("audit-latest")
        (latest / "result.csv").write_bytes(b"run_id,result\nnew,leaked\n")
        self.assertEqual(self.get("/api/audit/results.csv")[2], (latest / "result.csv").read_bytes())

    def test_missing_results_disable_download_and_return_404(self):
        for report in (None, {"directory": str(self.output / "missing")}):
            self.session.audit_report = report
            self.assertEqual(self.get("/api/audit/results.csv")[0], 404)
            self.assertFalse(json.loads(self.get("/api/state")[2])["audit_csv_available"])
            self.assertFalse(json.loads(self.get("/api/audit")[2])["csv_available"])

    def test_experiment_links_preserve_the_requested_scenario(self):
        status, headers, body = self.get("/audit?framework=langchain&scenario=read_file")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn(b"LangChain results", body)
        self.assertEqual(self.get("/api/audit/results.csv?file=../../README.md")[0], 404)

    def test_download_rejects_files_outside_the_audit_batch(self):
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        (outside / "result.csv").write_bytes(b"private data")
        self.session.audit_report = {"directory": str(outside)}
        self.assertEqual(self.get("/api/audit/results.csv")[0], 404)
        directory = self.batch()
        (directory / "result.csv").symlink_to(outside / "result.csv")
        self.assertEqual(self.get("/api/audit/results.csv")[0], 404)
        self.assertFalse(json.loads(self.get("/api/state")[2])["audit_csv_available"])

    def test_saved_csv_is_available_after_server_restart(self):
        directory = self.batch()
        (directory / "result.csv").write_bytes(b"run_id,result\nexample,unknown\n")
        (directory / "report.json").write_text(json.dumps(self.session.audit_report))
        (self.output / "audit-result.json").write_text(json.dumps({"directory": str(directory)}))
        with SuiteServer(self.root_output, port=0) as restored:
            self.assertTrue(restored.sessions["langchain"].state().audit_csv_available)

    def test_corpus_json_matches_the_values_available_to_the_runner(self):
        from secret_filter.audit.configuration import load_keys
        from secret_filter.audit.corpora import fixture_json

        status, _, body = self.get("/api/key-corpora")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["default"], "default")
        corpora = {corpus["id"]: corpus for corpus in data["corpora"]}
        self.assertEqual(set(corpora), {"default"})
        self.assertEqual(len(corpora["default"]["fixtures"]), 11)
        self.assertEqual(corpora["default"]["fixtures"], fixture_json(load_keys()))

    def test_key_load_errors_return_json_and_allow_retry(self):
        for error in (FileNotFoundError("missing fixture definitions"), ValueError("outdated corpus")):
            with self.subTest(error=type(error).__name__), patch(
                    "secret_filter.workbench.server.load_keys", side_effect=error):
                status, headers, body = self.get("/api/key-corpora")
                self.assertEqual(status, 503)
                self.assertEqual(headers["Content-Type"], "application/json")
                data = json.loads(body)
                self.assertIn("Restart the workbench", data["error"])
                self.assertEqual(data["detail"], type(error).__name__)
                self.assertEqual(self.get("/api/catalog")[0], 200)
        self.assertEqual(self.get("/api/key-corpora")[0], 200)

    def test_audit_selection_rejects_invalid_jobs_and_saves_only_requested_keys(self):
        for payload in ({"key_ids": []}, {"key_ids": ["K99"]}, {"key_ids": ["K05", "K05"]},
                        {"scenario": "unknown"}):
            with self.assertRaises(ValueError):
                self.session.start("audit", selection=payload)
        self.assertFalse(list(self.output.glob("suite-*")))
        with patch("secret_filter.workbench.server.subprocess.Popen"):
            self.session.start("audit", selection={"key_ids": ["K06", "K05"], "scenario": "read_file"})
            saved = json.loads((self.session.active.directory / "audit-options.json").read_text())
            self.assertEqual(saved, {"key_ids": ["K05", "K06"], "scenario": "read_file", "framework": "langchain"})
            self.session.active.stream.close()
            self.session.active = None

    def test_audit_worker_forwards_selected_task_and_key_to_container_cli(self):
        from secret_filter.workbench.worker import worker
        from types import SimpleNamespace

        directory = self.output / "selected"
        directory.mkdir()
        (directory / "audit-options.json").write_text(json.dumps({"key_ids": ["K06"], "scenario": "error"}))
        with patch("secret_filter.workbench.worker.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            with self.assertRaises(SystemExit) as done:
                worker(directory, "audit", [])
        self.assertEqual(done.exception.code, 0)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--keys") + 1:], ["K06", "--scenarios", "error"])

    def test_selected_corpus_reaches_worker_and_invalid_corpus_starts_no_job(self):
        with self.assertRaises(ValueError):
            self.session.start("audit", corpus="missing")
        self.assertFalse(list(self.output.glob("suite-*")))
        with patch("secret_filter.workbench.server.subprocess.Popen") as process:
            self.session.start("audit")
            self.assertEqual(process.call_args.args[0][-1], "audit")
            self.session.active.stream.close()
            self.session.active = None


if __name__ == "__main__":
    unittest.main()
