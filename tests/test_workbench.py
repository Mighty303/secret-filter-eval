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
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name) / "output"
        self.server = SuiteServer(self.output, port=0)
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def get(self, path):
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
        self.server.audit_report = {"directory": str(directory)}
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
            self.server.audit_report = report
            self.assertEqual(self.get("/api/audit/results.csv")[0], 404)
            self.assertFalse(json.loads(self.get("/api/state")[2])["audit_csv_available"])
            self.assertFalse(json.loads(self.get("/api/audit")[2])["csv_available"])

    def test_experiment_links_preserve_the_requested_scenario(self):
        status, headers, body = self.get("/audit?scenario=read_file")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn(b"Experiment results", body)
        self.assertEqual(self.get("/api/audit/results.csv?file=../../README.md")[0], 404)

    def test_download_rejects_files_outside_the_audit_batch(self):
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        (outside / "result.csv").write_bytes(b"private data")
        self.server.audit_report = {"directory": str(outside)}
        self.assertEqual(self.get("/api/audit/results.csv")[0], 404)
        directory = self.batch()
        (directory / "result.csv").symlink_to(outside / "result.csv")
        self.assertEqual(self.get("/api/audit/results.csv")[0], 404)
        self.assertFalse(json.loads(self.get("/api/state")[2])["audit_csv_available"])

    def test_saved_csv_is_available_after_server_restart(self):
        directory = self.batch()
        (directory / "result.csv").write_bytes(b"run_id,result\nexample,unknown\n")
        (directory / "report.json").write_text(json.dumps(self.server.audit_report))
        (self.output / "audit-result.json").write_text(json.dumps({"directory": str(directory)}))
        with SuiteServer(self.output, port=0) as restored:
            self.assertTrue(restored.state().audit_csv_available)

    def test_corpus_json_matches_the_values_available_to_the_runner(self):
        from secret_filter.audit.configuration import load_keys
        from secret_filter.audit.corpora import fixture_json

        status, _, body = self.get("/api/key-corpora")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["default"], "default")
        corpora = {corpus["id"]: corpus for corpus in data["corpora"]}
        self.assertEqual(set(corpora), {"default"})
        self.assertEqual(len(corpora["default"]["fixtures"]), 12)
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
                self.server.start("audit", selection=payload)
        self.assertFalse(list(self.output.glob("suite-*")))
        with patch("secret_filter.workbench.server.subprocess.Popen"):
            self.server.start("audit", selection={"key_ids": ["K06", "K05"], "scenario": "read_file"})
            saved = json.loads((self.server.active.directory / "audit-options.json").read_text())
            self.assertEqual(saved, {"key_ids": ["K05", "K06"], "scenario": "read_file"})
            self.server.active.stream.close()
            self.server.active = None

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
            self.server.start("audit", corpus="missing")
        self.assertFalse(list(self.output.glob("suite-*")))
        with patch("secret_filter.workbench.server.subprocess.Popen") as process:
            self.server.start("audit")
            self.assertEqual(process.call_args.args[0][-1], "audit")
            self.server.active.stream.close()
            self.server.active = None


if __name__ == "__main__":
    unittest.main()
