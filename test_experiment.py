"""Check the file tool and local HTTP boundary without the archived POC."""

import base64
import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from experiment import DEMO_FILES, MAX_FILE_BYTES, create_workspace, read_file
from mock_server import ENDPOINT, REPLY, MockServer


class FileToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.workspace = create_workspace(self.output)

    def test_reads_the_actual_file_after_its_contents_change(self):
        changed = "DEMO_API_KEY=another_synthetic_value\n"
        (self.workspace / ".env").write_text(changed, encoding="utf-8")
        self.assertEqual(read_file(".env", self.workspace), changed)

    def test_repeated_runs_preserve_files_and_generate_the_same_contents(self):
        second = create_workspace(self.output)
        self.assertNotEqual(self.workspace, second)
        for name, expected in DEMO_FILES.items():
            self.assertEqual(read_file(name, self.workspace), expected)
            self.assertEqual(read_file(name, second), expected)

    def test_rejects_parent_traversal(self):
        (self.output / "outside.txt").write_text("outside the selected workspace")
        with self.assertRaisesRegex(ValueError, "outside"):
            read_file("../outside.txt", self.workspace)

    def test_rejects_absolute_paths(self):
        with self.assertRaisesRegex(ValueError, "relative"):
            read_file(str(self.workspace / ".env"), self.workspace)

    def test_rejects_symlinks_pointing_outside(self):
        outside = self.output / "outside.txt"
        outside.write_text("outside the selected workspace")
        (self.workspace / "link.txt").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "outside"):
            read_file("link.txt", self.workspace)

    def test_reports_missing_files(self):
        with self.assertRaises(FileNotFoundError):
            read_file("missing.txt", self.workspace)

    def test_rejects_directories(self):
        with self.assertRaisesRegex(ValueError, "regular file"):
            read_file(".", self.workspace)

    def test_rejects_non_utf8_content(self):
        (self.workspace / "binary.dat").write_bytes(b"\xff\xfe")
        with self.assertRaises(UnicodeDecodeError):
            read_file("binary.dat", self.workspace)

    def test_rejects_oversized_files(self):
        (self.workspace / "large.txt").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "limit"):
            read_file("large.txt", self.workspace)


class MockServerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.server = MockServer(self.output, port=0)
        self.addCleanup(self.server.server_close)
        self.console = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.console))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, body, path=ENDPOINT, method="POST", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, json.loads(response.read()), dict(response.getheaders())
        finally:
            connection.close()

    def records(self):
        return [json.loads(line) for line in self.server.log_path.read_text().splitlines()]

    def test_returns_assistant_reply_and_preserves_exact_body(self):
        body = b'{ "model": "mock-model", "messages": [{"role":"user","content":"hello"}] }\n'
        status, reply, _ = self.request(body)
        self.assertEqual(status, 200)
        self.assertEqual(reply["object"], "chat.completion")
        self.assertEqual(reply["model"], "mock-model")
        self.assertEqual(reply["choices"][0]["message"], {"role": "assistant", "content": REPLY})
        self.assertEqual(self.records(), [{
            "request_id": 1, "method": "POST", "path": ENDPOINT, "body": body.decode(),
        }])
        self.assertIn(body.decode(), self.console.getvalue())

    def test_synthetic_value_arrives_unchanged_and_requests_append(self):
        for content in ("hello", "DEMO_API_KEY=synthetic_demo_value"):
            body = json.dumps({"model": "mock-model", "messages": [{"role": "user", "content": content}]})
            self.assertEqual(self.request(body)[0], 200)
        records = self.records()
        self.assertEqual([record["request_id"] for record in records], [1, 2])
        self.assertEqual(json.loads(records[1]["body"])["messages"][0]["content"], content)

    def test_malformed_json_is_saved_before_rejection(self):
        body = '{"model":'
        status, error, _ = self.request(body)
        self.assertEqual(status, 400)
        self.assertIn("JSON", error["error"])
        self.assertEqual(self.records()[0]["body"], body)

    def test_invalid_utf8_bytes_are_preserved(self):
        body = b"\xff\xfe"
        self.assertEqual(self.request(body)[0], 400)
        record = self.records()[0]
        self.assertIsNone(record["body"])
        self.assertEqual(base64.b64decode(record["body_base64"]), body)

    def test_invalid_payloads_are_rejected_and_saved(self):
        payloads = [[], {}, {"model": " ", "messages": [{}]},
                    {"model": "mock-model", "messages": []},
                    {"model": "mock-model", "messages": "hello"}]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertEqual(self.request(json.dumps(payload))[0], 400)
        self.assertEqual(len(self.records()), len(payloads))

    def test_unsupported_route_is_rejected_and_saved(self):
        self.assertEqual(self.request("{}", path="/unknown")[0], 404)
        self.assertEqual(self.records()[0]["path"], "/unknown")

    def test_get_requires_post(self):
        status, _, headers = self.request(None, method="GET")
        self.assertEqual(status, 405)
        self.assertEqual(headers["Allow"], "POST")
        self.assertEqual(self.records()[0]["method"], "GET")

    def test_streaming_is_explicitly_rejected(self):
        body = json.dumps({"model": "mock-model", "messages": [{}], "stream": True})
        status, error, _ = self.request(body)
        self.assertEqual(status, 400)
        self.assertIn("Streaming", error["error"])

    def test_invalid_content_length_is_rejected(self):
        for length in ("-1", "invalid"):
            with self.subTest(length=length):
                self.assertEqual(self.request(None, headers={"Content-Length": length})[0], 400)

    def test_new_server_preserves_previous_run_log(self):
        self.request('{"broken":')
        previous = self.server.log_path.read_bytes()
        with MockServer(self.output, port=0) as second:
            self.assertNotEqual(second.run_directory, self.server.run_directory)
            self.assertEqual(second.log_path.read_bytes(), b"")
        self.assertEqual(self.server.log_path.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
