"""Capture local model requests and return the next scripted model response."""

import argparse
import base64
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import mkdtemp
from typing import cast

from secret_filter.data import RequestRecord, ResponseRecord

ENDPOINT = "/v1/chat/completions"
MODEL = "scripted-model"
FINAL_REPLY = "Finished reading config.py and .env."
FILE_SCRIPT = [("call_config", "config.py"), ("call_env", ".env")]


def scripted_reply(messages: list) -> dict:
    """Advance using this conversation's tool results, never a global counter."""
    results = [
        message for message in messages
        if isinstance(message, dict) and message.get("role") == "tool"
    ]
    completed = [message.get("tool_call_id") for message in results]
    expected = [call_id for call_id, _ in FILE_SCRIPT]
    if len(completed) > len(expected) or completed != expected[:len(completed)]:
        raise ValueError("Unexpected tool-result sequence for the scripted model.")
    if len(completed) == len(FILE_SCRIPT):
        return {"role": "assistant", "content": FINAL_REPLY}
    call_id, path = FILE_SCRIPT[len(completed)]
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": path})},
        }],
    }


class MockServer(HTTPServer):
    def __init__(self, output: Path, port: int = 8099, *, prefix: str = "step2-", verbose: bool = True):
        super().__init__(("127.0.0.1", port), MockHandler)
        output.mkdir(parents=True, exist_ok=True)
        self.run_directory = Path(mkdtemp(prefix=prefix, dir=output))
        self.log_path = self.run_directory / "requests.jsonl"
        self.log_path.touch()
        self.response_log_path = self.run_directory / "responses.jsonl"
        self.response_log_path.touch()
        self.request_count = 0
        self.verbose = verbose

    def capture(self, method: str, path: str, body: bytes) -> int:
        self.request_count += 1
        record = RequestRecord(request_id=self.request_count, method=method, path=path, body=None)
        try:
            record.body = body.decode("utf-8")
        except UnicodeDecodeError:
            # Preserve the original bytes even when a request is not UTF-8.
            record.body_base64 = base64.b64encode(body).decode("ascii")
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(record.to_dict()) + "\n")
        if self.verbose:
            print(f"\nRequest {self.request_count}: {method} {path}", flush=True)
            print(record.body if record.body is not None else repr(body), flush=True)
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
        self.request_id = request_id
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
        if payload["model"] != MODEL:
            return self.respond(400, {"error": f"Unknown model. Use {MODEL}."})
        if not isinstance(payload.get("messages"), list) or not payload["messages"]:
            return self.respond(400, {"error": "messages must be a nonempty list."})
        if payload.get("stream", False) is not False:
            return self.respond(400, {"error": "Streaming is not implemented."})

        try:
            message = scripted_reply(payload["messages"])
        except ValueError as error:
            return self.respond(400, {"error": str(error)})

        self.respond(200, {
            "id": f"chatcmpl-mock-{request_id}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload["model"],
            "choices": [{
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if "tool_calls" in message else "stop",
            }],
        })

    do_GET = do_POST

    def respond(self, status: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        server = cast(MockServer, self.server)
        with server.response_log_path.open("a", encoding="utf-8") as log:
            record = ResponseRecord(request_id=self.request_id, status=status, body=body.decode("utf-8"))
            log.write(json.dumps(record.to_dict()) + "\n")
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8099, help="Local listening port (default: 8099).")
    args = parser.parse_args()
    output = Path(__file__).resolve().parent.parent / "output"
    with MockServer(output, port=args.port) as server:
        print(f"Mock endpoint: http://127.0.0.1:{server.server_port}{ENDPOINT}")
        print(f"Request log: {server.log_path}")
        print("Stop with Ctrl+C.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nServer stopped; request log preserved.")


if __name__ == "__main__":
    main()
