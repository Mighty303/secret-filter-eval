"""Save live evidence through the browser API without paid provider calls."""

from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from secret_filter.workbench.live import (LiveKeyRun, LiveOptions, LiveReport, csv_path,
                                         save_report, write_csv)
from secret_filter.workbench.server import SuiteServer
from secret_filter.workbench.publish import PublicationError


class RunLogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repo = Path(self.temporary.name) / "repo"
        publisher = patch("secret_filter.workbench.server.publish_saved_run", return_value={
            "published": True, "branch": "main", "commit": "verified-commit", "url": "https://github.com/example/repo/blob/main/docs/RUNS.md"})
        self.publisher = publisher.start()
        self.addCleanup(publisher.stop)
        self.server = SuiteServer(Path(self.temporary.name) / "output", port=0)
        self.session = self.server.sessions["langchain"]
        self.session.repo = self.repo
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, payload=None, *, origin=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json"}
            if origin:
                headers["Origin"] = origin
            path = "/api/frameworks/langchain/live" + ("/log" if payload is not None else "")
            connection.request("POST" if payload is not None else "GET", path,
                               body=json.dumps(payload) if payload is not None else None, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def finished_run(self):
        options = LiveOptions.parse({"model": "offline-model", "key_ids": ["K01"],
                                     "run_id": "LIVE-read_file-20261119T230000Z"})
        directory = self.session.output / options.run_id
        directory.mkdir()
        evidence = directory / "K01"
        evidence.mkdir()
        (evidence / "responses.jsonl").write_bytes(b'{"status":200,"body":"observed"}\n')
        report = LiveReport(options=options, directory=str(directory), error="Run cancelled.",
                            keys=[LiveKeyRun(key_id="K01", key_type="google_api_key",
                                             experiment_id="LIVE-read_file-K01",
                                             run_id=options.run_id + "-K01", error="Run cancelled.")])
        save_report(report)
        write_csv(report)
        (self.session.output / "live-result.json").write_text(json.dumps({"directory": str(directory)}))
        self.session.live_report = report
        self.session.live_directory = directory
        self.session.live_options = options
        return report

    def test_save_creates_log_preserves_evidence_and_stays_logged_after_restart(self):
        report = self.finished_run()
        self.assertFalse(self.request()[1]["logged"])
        status, data = self.request({"run_id": report.options.run_id, "notes": "Trial | café\nsecond line"})
        self.assertEqual(status, 200)
        self.assertEqual((self.repo / data["path"]).read_bytes(), csv_path(report).read_bytes())
        archive = self.repo / "results" / report.options.run_id
        self.assertEqual((archive / "result.json").read_bytes(),
                         (Path(report.directory) / "result.json").read_bytes())
        self.assertEqual((archive / "K01" / "responses.jsonl").read_bytes(),
                         (Path(report.directory) / "K01" / "responses.jsonl").read_bytes())
        log_path = self.repo / "docs" / "RUNS.md"
        log = log_path.read_text()
        self.assertIn("Trial \\| café second line", log)
        self.assertIn(data["path"], log)
        self.assertTrue(self.request()[1]["logged"])
        self.assertEqual(self.request({"run_id": report.options.run_id})[0], 409)
        self.assertEqual(log_path.read_text(), log)
        with SuiteServer(self.server.output, port=0) as restored:
            restored.sessions["langchain"].repo = self.repo
            self.assertTrue(restored.sessions["langchain"].live_state().logged)

    def test_missing_running_stale_and_invalid_requests_write_nothing(self):
        self.assertEqual(self.request({})[0], 400)
        report = self.finished_run()
        self.assertEqual(self.request({"run_id": "older-run"})[0], 409)
        for notes in (None, 42, "x" * 301):
            self.assertEqual(self.request({"run_id": report.options.run_id, "notes": notes})[0], 400)
        self.session.active = Mock(kind="live")
        with patch.object(self.session, "refresh"):
            self.assertEqual(self.request({"run_id": report.options.run_id})[0], 409)
        self.session.active = None
        self.assertFalse(self.repo.exists())

    def test_credentials_and_symlinks_are_rejected_before_copying(self):
        report = self.finished_run()
        directory = Path(report.directory)
        credential = "offline-provider-authentication"
        payload = {"run_id": report.options.run_id}
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": credential}):
            self.assertEqual(self.request({**payload, "notes": credential})[0], 400)
            (directory / "output.txt").write_text(credential)
            self.assertEqual(self.request(payload)[0], 400)
        (directory / "output.txt").write_text("clean")
        (directory / "external").symlink_to(self.repo / "private")
        self.assertEqual(self.request(payload)[0], 400)
        self.assertFalse(self.repo.exists())

    def test_copy_and_log_failures_roll_back_and_allow_retry(self):
        report = self.finished_run()
        payload = {"run_id": report.options.run_id}
        self.assertEqual(self.request(payload, origin="https://example.com")[0], 403)
        with patch("secret_filter.workbench.run_log.shutil.copytree", side_effect=OSError("disk full")):
            status, data = self.request(payload)
        self.assertEqual(status, 503)
        self.assertIn("could not be saved", data["error"])
        self.assertFalse((self.repo / "docs" / "RUNS.md").exists())
        self.assertFalse(list((self.repo / "results").iterdir()))
        with patch("secret_filter.workbench.run_log.Path.replace", side_effect=OSError("read only log")):
            self.assertEqual(self.request(payload)[0], 503)
        self.assertFalse(list((self.repo / "results").iterdir()))
        self.assertEqual(self.request(payload)[0], 200)

    def test_existing_archive_is_preserved(self):
        report = self.finished_run()
        archive = self.repo / "results" / report.options.run_id
        archive.mkdir(parents=True)
        marker = archive / "keep.txt"
        marker.write_text("Existing research evidence")
        self.assertEqual(self.request({"run_id": report.options.run_id})[0], 400)
        self.assertEqual(marker.read_text(), "Existing research evidence")
        self.assertFalse((self.repo / "docs" / "RUNS.md").exists())

    def test_failed_push_keeps_data_retryable_and_does_not_claim_it_is_logged(self):
        report = self.finished_run()
        payload = {"run_id": report.options.run_id, "notes": "Preserve these notes"}
        self.publisher.side_effect = PublicationError("GitHub rejected the publish. Retry.")
        status, data = self.request(payload)
        self.assertEqual(status, 503)
        self.assertFalse(data["published"])
        self.assertFalse(self.request()[1]["logged"])
        self.assertTrue((self.repo / "results" / report.options.run_id / "result.json").is_file())
        self.publisher.side_effect = None
        status, data = self.request(payload)
        self.assertEqual(status, 200)
        self.assertTrue(data["published"])
        self.assertEqual(data["branch"], "main")
        self.assertTrue(self.request()[1]["logged"])
        log = (self.repo / "docs" / "RUNS.md").read_text()
        self.assertEqual(log.count("Preserve these notes"), 1)


if __name__ == "__main__":
    unittest.main()
