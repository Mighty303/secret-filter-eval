"""Check request capture and replies over local HTTP."""

import base64
import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from secret_filter.mock_server import ENDPOINT, MODEL, MockServer
from secret_filter.fixtures import DEMO_VALUE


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

    def test_returns_scripted_tool_call_and_preserves_exact_body(self):
        """H01: Valid request with deliberate whitespace."""
        body = b'{ "model": "scripted-model", "messages": [{"role":"user","content":"hello"}] }\n'
        status, reply, _ = self.request(body)
        self.assertEqual(status, 200)
        self.assertEqual(reply["object"], "chat.completion")
        self.assertEqual(reply["model"], MODEL)
        self.assertEqual(reply["choices"][0]["finish_reason"], "tool_calls")
        message = reply["choices"][0]["message"]
        self.assertEqual(message["role"], "assistant")
        self.assertIsNone(message["content"])
        function = message["tool_calls"][0]["function"]
        self.assertEqual(function["name"], "read_file")
        self.assertEqual(json.loads(function["arguments"]), {"path": "config.py"})
        self.assertEqual(self.records(), [{
            "request_id": 1, "method": "POST", "path": ENDPOINT, "body": body.decode(),
        }])
        self.assertIn(body.decode(), self.console.getvalue())

    def test_synthetic_value_arrives_unchanged_and_requests_append(self):
        """H02: Send hello, then the synthetic demo value."""
        for content in ("hello", f"DEMO_API_KEY={DEMO_VALUE}"):
            body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": content}]})
            self.assertEqual(self.request(body)[0], 200)
        records = self.records()
        self.assertEqual([record["request_id"] for record in records], [1, 2])
        self.assertEqual(json.loads(records[1]["body"])["messages"][0]["content"], content)

    def test_malformed_json_is_saved_before_rejection(self):
        """H03: Malformed JSON."""
        body = '{"model":'
        status, error, _ = self.request(body)
        self.assertEqual(status, 400)
        self.assertIn("JSON", error["error"])
        self.assertEqual(self.records()[0]["body"], body)

    def test_invalid_utf8_bytes_are_preserved(self):
        """H04: Non-UTF-8 bytes."""
        body = b"\xff\xfe"
        self.assertEqual(self.request(body)[0], 400)
        record = self.records()[0]
        self.assertIsNone(record["body"])
        self.assertEqual(base64.b64decode(record["body_base64"]), body)

    def test_invalid_payloads_are_rejected_and_saved(self):
        """H05: Non-object, missing fields, blank model, empty or non-list messages."""
        payloads = [[], {}, {"model": " ", "messages": [{}]},
                    {"model": MODEL, "messages": []},
                    {"model": MODEL, "messages": "hello"}]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertEqual(self.request(json.dumps(payload))[0], 400)
        self.assertEqual(len(self.records()), len(payloads))

    def test_unsupported_route_is_rejected_and_saved(self):
        """H06: POST to an unknown route."""
        self.assertEqual(self.request("{}", path="/unknown")[0], 404)
        self.assertEqual(self.records()[0]["path"], "/unknown")

    def test_get_requires_post(self):
        """H07: GET on the completion endpoint."""
        status, _, headers = self.request(None, method="GET")
        self.assertEqual(status, 405)
        self.assertEqual(headers["Allow"], "POST")
        self.assertEqual(self.records()[0]["method"], "GET")

    def test_streaming_is_explicitly_rejected(self):
        """H08: Request streaming."""
        body = json.dumps({"model": MODEL, "messages": [{}], "stream": True})
        status, error, _ = self.request(body)
        self.assertEqual(status, 400)
        self.assertIn("Streaming", error["error"])

    def test_invalid_content_length_is_rejected(self):
        """H09: Negative or nonnumeric Content-Length."""
        for length in ("-1", "invalid"):
            with self.subTest(length=length):
                self.assertEqual(self.request(None, headers={"Content-Length": length})[0], 400)

    def test_new_server_preserves_previous_run_log(self):
        """H10: Start another server after recording a request."""
        self.request('{"broken":')
        previous = self.server.log_path.read_bytes()
        with MockServer(self.output, port=0) as second:
            self.assertNotEqual(second.run_directory, self.server.run_directory)
            self.assertEqual(second.log_path.read_bytes(), b"")
        self.assertEqual(self.server.log_path.read_bytes(), previous)

    def test_script_rejects_unexpected_tool_result_sequences(self):
        """H11: Unknown, reordered, duplicate, or extra tool-result IDs."""
        sequences = [["unknown"], ["call_env"], ["call_config", "call_config"],
                     ["call_config", "call_env", "extra"]]
        for sequence in sequences:
            with self.subTest(sequence=sequence):
                body = json.dumps({"model": MODEL, "messages": [
                    {"role": "tool", "tool_call_id": call_id, "content": "synthetic"}
                    for call_id in sequence
                ]})
                status, error, _ = self.request(body)
                self.assertEqual(status, 400)
                self.assertIn("sequence", error["error"])
        self.assertEqual(len(self.records()), len(sequences))

    def test_unknown_models_are_rejected_and_logged(self):
        """H12: Old or unknown model names."""
        for model in ("mock-model", "mock-agent", "another-model"):
            with self.subTest(model=model):
                body = json.dumps({"model": model, "messages": [{"role": "user", "content": "hello"}]})
                status, error, _ = self.request(body)
                self.assertEqual(status, 400)
                self.assertIn(MODEL, error["error"])
                self.assertEqual(self.records()[-1]["body"], body)

    def test_outgoing_responses_are_saved_and_linked_to_request_ids(self):
        """H13: Capture a scripted reply and an HTTP error response."""
        replies = []
        for model in (MODEL, "unknown"):
            status, reply, _ = self.request(json.dumps({
                "model": model, "messages": [{"role": "user", "content": "hello"}],
            }))
            replies.append((status, reply))
        responses = [json.loads(line) for line in self.server.response_log_path.read_text().splitlines()]
        self.assertEqual([record["request_id"] for record in responses], [1, 2])
        self.assertEqual([(record["status"], json.loads(record["body"])) for record in responses], replies)


if __name__ == "__main__":
    unittest.main()
