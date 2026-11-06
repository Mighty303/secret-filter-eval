"""Step 2: capture model requests locally and return a fixed reply."""

import base64
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import mkdtemp
from typing import cast

ENDPOINT = "/v1/chat/completions"
REPLY = "Mock reply received."


class MockServer(HTTPServer):
    def __init__(self, output: Path, port: int = 8099):
        super().__init__(("127.0.0.1", port), MockHandler)
        output.mkdir(parents=True, exist_ok=True)
        self.run_directory = Path(mkdtemp(prefix="step2-", dir=output))
        self.log_path = self.run_directory / "requests.jsonl"
        self.log_path.touch()
        self.request_count = 0

    def capture(self, method: str, path: str, body: bytes) -> int:
        self.request_count += 1
        record = {"request_id": self.request_count, "method": method, "path": path}
        try:
            record["body"] = body.decode("utf-8")
        except UnicodeDecodeError:
            # Preserve the original bytes even when a request is not UTF-8.
            record["body"] = None
            record["body_base64"] = base64.b64encode(body).decode("ascii")
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(record) + "\n")
        print(f"\nRequest {self.request_count}: {method} {path}", flush=True)
        print(record["body"] if record["body"] is not None else repr(body), flush=True)
        return self.request_count


class MockHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length_error = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0:
                raise ValueError
        except ValueError:
            length = 0
            length_error = "Content-Length must be a nonnegative integer."

        body = self.rfile.read(length)
        # MockServer installs this handler, so its server has capture().
        server = cast(MockServer, self.server)
        request_id = server.capture(self.command, self.path, body)
        if self.path != ENDPOINT:
            return self.respond(404, {"error": "Unknown endpoint."})
        if self.command != "POST":
            return self.respond(405, {"error": "Use POST for this endpoint."})
        if length_error:
            return self.respond(400, {"error": length_error})
        if self.headers.get("Transfer-Encoding"):
            return self.respond(400, {"error": "Use Content-Length; chunked requests are unsupported."})

        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self.respond(400, {"error": "Body must be UTF-8 JSON."})
        if not isinstance(payload, dict):
            return self.respond(400, {"error": "Body must be a JSON object."})
        if not isinstance(payload.get("model"), str) or not payload["model"].strip():
            return self.respond(400, {"error": "model must be a nonempty string."})
        if not isinstance(payload.get("messages"), list) or not payload["messages"]:
            return self.respond(400, {"error": "messages must be a nonempty list."})
        if payload.get("stream", False) is not False:
            return self.respond(400, {"error": "Streaming is not implemented."})

        self.respond(200, {
            "id": f"chatcmpl-mock-{request_id}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload["model"],
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": REPLY},
                "finish_reason": "stop",
            }],
        })

    do_GET = do_POST

    def respond(self, status: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if status == 405:
            self.send_header("Allow", "POST")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        """Request bodies are printed by capture() instead of access logs."""


def main() -> None:
    output = Path(__file__).resolve().parent.parent / "output"
    with MockServer(output) as server:
        print(f"Mock endpoint: http://127.0.0.1:{server.server_port}{ENDPOINT}")
        print(f"Request log: {server.log_path}")
        print("Stop with Ctrl+C.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nServer stopped; request log preserved.")


if __name__ == "__main__":
    main()
