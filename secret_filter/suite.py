"""Local experiment workbench. Start with python -m secret_filter.suite."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from threading import Event, RLock
from typing import cast

from secret_filter.credentials import CredentialStore, KeychainError, MacKeychain
from secret_filter.research import run_experiment, validate
from secret_filter.scenarios import DEFAULT_KEY, PROFILES, SOURCE, catalog

ROOT = Path(__file__).resolve().parent.parent


class SuiteServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, output: Path, *, port=8100, credentials=None, runner=run_experiment):
        self.output = output.resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.credentials = credentials or CredentialStore()
        self.token = secrets.token_urlsafe(32)
        self.runner = runner
        self.lock = RLock()
        self.active = None
        self.cancel_event = Event()
        self.history = []
        saved = sorted(self.output.glob("experiment-*/summary.json"), key=lambda file: file.stat().st_mtime_ns, reverse=True)
        for file in saved[:100]:
            try:
                record = json.loads(file.read_text(encoding="utf-8"))
                if isinstance(record, dict) and all(k in record for k in ("run_id", "config", "workflow", "task")):
                    self.history.append(record)
            except (ValueError, OSError):
                continue
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="experiment")
        super().__init__(("127.0.0.1", port), SuiteHandler)

    def state(self):
        with self.lock:
            return {"active": dict(self.active) if self.active else None, "history": list(self.history)}

    def start(self, payload):
        experiments = payload.get("experiments")
        profiles = payload.get("profiles")
        if (not isinstance(experiments, list) or not 1 <= len(experiments) <= 3
                or any(type(item) is not int or item not in (1, 2, 3) for item in experiments)
                or len(set(experiments)) != len(experiments)):
            raise ValueError("Select experiments 1–3 without duplicates.")
        if (not isinstance(profiles, list) or not 1 <= len(profiles) <= 4
                or any(not isinstance(item, str) or item not in PROFILES for item in profiles)
                or len(set(profiles)) != len(profiles)):
            raise ValueError("Choose at least one protection profile without duplicates.")
        config = payload.get("config")
        if not isinstance(config, dict):
            raise ValueError("Send experiment configuration.")
        prompts = payload.get("prompts", {})
        if not isinstance(prompts, dict):
            raise ValueError("Prompts must be an object keyed by experiment number.")
        with self.lock:
            if self.active:
                raise RuntimeError("Wait for the current experiment batch to finish.")
            api_key = self.credentials.get(config.get("provider", "anthropic")) if config.get("mode") == "live" else ""
            cases = []
            for experiment in experiments:
                for profile in profiles:
                    case = {**config, "experiment_type": experiment, "profile": profile}
                    if str(experiment) in prompts:
                        case["prompt"] = prompts[str(experiment)]
                    validated = validate(case, api_key)
                    # The runner inserts the selected fixture into the prompt template.
                    if "prompt" in case:
                        validated["prompt"] = case["prompt"]
                    else:
                        validated.pop("prompt")
                    cases.append(validated)
            self.active = {"completed": 0, "total": len(cases), "mode": config.get("mode", "scripted"),
                           "started_at": datetime.now(timezone.utc).isoformat(), "current": None, "stopping": False}
            self.cancel_event.clear()
            self.pool.submit(self._run, cases, api_key)

    def _run(self, cases, api_key):
        try:
            for config in cases:
                if self.cancel_event.is_set():
                    break
                with self.lock:
                    self.active["current"] = {"experiment_type": config["experiment_type"], "profile": config["profile"]}
                summary = self.runner(self.output, config, api_key=api_key, cancel_event=self.cancel_event)
                with self.lock:
                    self.history.insert(0, summary)
                    self.history = self.history[:100]
                    self.active["completed"] += 1
        except Exception as error:
            # Never serialize arbitrary exception text: an upstream error may echo a key.
            with self.lock:
                self.history.insert(0, {"run_id": "batch-error-" + secrets.token_hex(4),
                                        "workflow": "incomplete", "error": type(error).__name__,
                                        "message": "The batch stopped before completing. Review configuration and local permissions."})
        finally:
            with self.lock:
                self.active = None

    def change_credentials(self, payload):
        with self.lock:
            if self.active:
                raise RuntimeError("Wait for the current batch before replacing or forgetting a key.")
            if payload.get("operation") == "forget":
                self.credentials.forget(payload.get("provider"))
            elif payload.get("operation") == "save":
                self.credentials.save(payload.get("provider"), payload.get("api_key"), payload.get("storage"))
            else:
                raise ValueError("Choose save or forget.")

    def server_close(self):
        self.cancel_event.set()
        self.pool.shutdown(wait=True)
        with self.credentials.lock:
            self.credentials.memory.clear()
        super().server_close()


class SuiteHandler(BaseHTTPRequestHandler):
    def respond(self, status, value, content_type="application/json"):
        body = json.dumps(value).encode() if content_type == "application/json" else value
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def authorized(self, *, mutation=False):
        server = cast(SuiteServer, self.server)
        origin = f"http://127.0.0.1:{server.server_port}"
        if self.headers.get("Host") != origin.removeprefix("http://"):
            return False
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return False
        if mutation and self.headers.get("Origin") != origin:
            return False
        if self.path.startswith("/api/") and not secrets.compare_digest(self.headers.get("X-Lab-Token", "").encode(), server.token.encode()):
            return False
        return True

    def do_GET(self):
        server = cast(SuiteServer, self.server)
        if not self.authorized():
            return self.respond(403, {"error": "Open the workbench at its local address."})
        if self.path == "/":
            html = Path(__file__).with_suffix(".html").read_text(encoding="utf-8").replace("__LAB_TOKEN__", server.token)
            return self.respond(200, html.encode(), "text/html; charset=utf-8")
        if self.path in ("/suite.js", "/suite.css"):
            extension = self.path.rsplit(".", 1)[1]
            mime = "application/javascript" if extension == "js" else "text/css"
            return self.respond(200, Path(__file__).with_suffix("." + extension).read_bytes(), mime + "; charset=utf-8")
        if self.path == "/api/catalog":
            return self.respond(200, {"experiments": catalog(), "profiles": PROFILES, "source": SOURCE,
                                      "synthetic_key": DEFAULT_KEY, "keychain_enabled": server.credentials.keychain is not None})
        if self.path == "/api/state":
            return self.respond(200, server.state())
        if self.path == "/api/credentials":
            return self.respond(200, server.credentials.status())
        return self.respond(404, {"error": "Unknown route."})

    def do_POST(self):
        server = cast(SuiteServer, self.server)
        if not self.authorized(mutation=True):
            return self.respond(403, {"error": "Use the workbench's local page to make changes."})
        if self.path not in ("/api/run", "/api/credentials", "/api/cancel"):
            return self.respond(404, {"error": "Unknown route."})
        if self.headers.get_content_type() != "application/json":
            return self.respond(415, {"error": "Send JSON."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 32768:
                raise ValueError("Invalid request length.")
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Chunked requests are unsupported.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Send a JSON object.")
            if self.path == "/api/cancel":
                with server.lock:
                    server.cancel_event.set()
                    if server.active:
                        server.active["stopping"] = True
                return self.respond(200, {"stopping": True})
            if self.path == "/api/credentials":
                server.change_credentials(payload)
                return self.respond(200, server.credentials.status())
            server.start(payload)
            return self.respond(202, {"started": True})
        except (ValueError, TypeError) as error:
            return self.respond(400, {"error": str(error)})
        except KeychainError as error:
            return self.respond(503, {"error": str(error)})
        except RuntimeError as error:
            return self.respond(409, {"error": str(error)})

    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--output", type=Path, default=ROOT / "output")
    parser.add_argument("--allow-keychain", action="store_true", help="Enable opt-in macOS Keychain caching.")
    args = parser.parse_args()
    credentials = CredentialStore(keychain=MacKeychain() if args.allow_keychain else None)
    with SuiteServer(args.output, port=args.port, credentials=credentials) as server:
        print(f"Experiment workbench: http://127.0.0.1:{server.server_port}", flush=True)
        print("Stop with Ctrl+C. Session keys are forgotten when this process exits.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
