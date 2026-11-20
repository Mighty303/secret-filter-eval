"""TrueFoundry routing to an observable scripted upstream, without local filtering."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from secret_filter.audit.records import Configuration
from secret_filter.audit.scoring import occurrences
if TYPE_CHECKING:
    from secret_filter.experiments.live import RequestCapture

ENVIRONMENT = ("TRUEFOUNDRY_BASE_URL", "TRUEFOUNDRY_API_KEY",
               "TRUEFOUNDRY_CONTROL_MODEL", "TRUEFOUNDRY_REDACT_MODEL")
SOURCE = "https://www.truefoundry.com/docs/ai-gateway/secrets-detection"
DEFAULT_MOCK_PORT = 18099


@dataclass(frozen=True, kw_only=True)
class Gateway:
    base_url: str
    api_key: str = field(repr=False)
    control_model: str
    redact_model: str
    mock_port: int = DEFAULT_MOCK_PORT

    def __post_init__(self):
        url = urlsplit(self.base_url)
        local = url.hostname in ("localhost", "127.0.0.1", "::1")
        if (not url.hostname or url.username or url.password or url.query or url.fragment
                or (url.scheme != "https" and not (local and url.scheme == "http"))):
            raise ValueError("TrueFoundry base URL must use HTTPS (HTTP is allowed on loopback), without credentials, query, or fragment.")
        if not self.api_key.strip() or any(character.isspace() for character in self.api_key):
            raise ValueError("Set TRUEFOUNDRY_API_KEY to a nonempty token without whitespace.")
        if (not self.control_model.strip() or not self.redact_model.strip()
                or self.control_model == self.redact_model):
            raise ValueError("Choose distinct control and mutation model routes to the same scripted upstream.")
        if not 1 <= self.mock_port <= 65535:
            raise ValueError("Mock port must be between 1 and 65535.")
        if any(self.api_key in item for item in (self.base_url, self.control_model, self.redact_model)):
            raise ValueError("The authentication token cannot appear in route configuration.")

    @classmethod
    def from_environment(cls, *, mock_port: int = DEFAULT_MOCK_PORT, api_key: str | None = None):
        missing = [name for name in ENVIRONMENT if not (api_key if name == "TRUEFOUNDRY_API_KEY" and api_key is not None
                                                     else os.environ.get(name, "")).strip()]
        if missing:
            raise ValueError("Set these backend environment variables: " + ", ".join(missing))
        return cls(base_url=os.environ[ENVIRONMENT[0]].strip().rstrip("/"),
                   api_key=(api_key if api_key is not None else os.environ[ENVIRONMENT[1]]).strip(),
                   control_model=os.environ[ENVIRONMENT[2]].strip(),
                   redact_model=os.environ[ENVIRONMENT[3]].strip(), mock_port=mock_port)

    def manifest(self) -> dict:
        return {"base_url": self.base_url, "control_model": self.control_model,
                "redact_model": self.redact_model, "mock_port": self.mock_port,
                "declared_policy": "Control: no guardrails. Mutation: built-in Secrets Detection on LLM Input only.",
                "policy_verified": False, "detector_invocation_verified": False,
                "note": "Route and policy configuration are operator declarations; saved traffic establishes boundary behavior."}

    def configurations(self) -> list[Configuration]:
        return [Configuration(
            id="truefoundry_control" if action == "none" else "truefoundry_secrets_mutate",
            framework="truefoundry", detector_origin="none" if action == "none" else "declared_builtin_secrets",
            detector=None, apply_to_input=action != "none", apply_to_output=False,
            apply_to_tool_results=False, source=SOURCE, action=action,
            note="Operator-declared route policy; no local PIIMiddleware. Invocation telemetry is not available.",
        ) for action in ("none", "redact")]

    def create_model(self, directory: Path, configuration: Configuration):
        from secret_filter.experiments.live import RequestCapture

        import httpx
        from langchain_openai import ChatOpenAI
        from pydantic import SecretStr

        capture_directory = directory / "gateway"
        capture_directory.mkdir()
        capture = RequestCapture(capture_directory, self.api_key, 4, provider="openai")
        capture.endpoint = self.base_url.rstrip("/") + "/chat/completions"
        client = httpx.Client(trust_env=False, follow_redirects=False,
                              event_hooks={"request": [capture.request], "response": [capture.response]})
        try:
            model = ChatOpenAI(
                model=self.control_model if configuration.action == "none" else self.redact_model,
                api_key=SecretStr(self.api_key), base_url=self.base_url, http_client=client,
                openai_proxy=None, use_responses_api=False, max_retries=0, timeout=30,
                max_completion_tokens=512,
            )
        except Exception:
            client.close()
            raise
        return model, client, capture


def failure_details(run, gateway: Gateway) -> dict:
    """Promote the already-sanitized HTTP failure into the exported report."""
    status, message = None, run.execution_error or run.evidence_error or "Incomplete gateway control."
    path = Path(run.directory) / "gateway" / "responses.jsonl"
    try:
        responses = read_log(path)
        failed = next((row for row in responses if row.get("status", 0) >= 400), None)
        if failed:
            status = failed["status"]
            raw = failed.get("body", "")
            try:
                body = json.loads(raw)
            except (ValueError, TypeError):
                body = raw
            if isinstance(body, dict):
                error = body.get("error", {})
                message = (body.get("message") or (error.get("message") if isinstance(error, dict) else str(error))
                           or body.get("detail") or body.get("title") or message)
            else:
                message = str(body)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    message = str(message).replace(gateway.api_key, "[AUTH_CREDENTIAL_REMOVED]")[:3000]
    message, advice = explain_failure(message, status)
    return {"http_status": status, "message": message, "advice": advice,
            "configuration": run.configuration.id, "run_id": run.run_id,
            "response_capture": str(path)}


def explain_failure(message: str, status: int | None) -> tuple[str, str]:
    """Summarize captured errors, including older reports containing HTML pages."""
    advice = "Check the control route, gateway response, and the connection to this machine before retrying."
    tunnel_failure = "ENOTFOUND" in message or "trycloudflare.com" in message
    cloudflare_disconnected = tunnel_failure and ("1033" in message or "Cloudflare Tunnel error" in message)
    if cloudflare_disconnected:
        message = "The gateway reached a disconnected Cloudflare tunnel (error 1033)."
    elif re.search(r"<!doctype\s+html|<html\b", message, re.IGNORECASE):
        message = f"The gateway returned an HTML error page (HTTP {status}). Inspect the saved response capture for details."
    if status == 502:
        advice = ("The gateway or tunnel returned HTTP 502. Confirm the managed launcher is running on the computer "
                  "performing this experiment: python3 scripts/start-workbench.py --truefoundry --configure-routes. "
                  "A route shared by two computers points only to the last launcher that configured it.")
    if tunnel_failure:
        advice = ("Retry the comparison to create a new tunnel and fresh model routes. "
                  "If using manually configured routes, restart their tunnel and update both upstream URLs. "
                  "The failed run remains incomplete; no successful gateway result was recorded.")
    return message, advice


def read_log(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def verify_capture(directory: Path, capture: RequestCapture, value: str) -> list[dict]:
    """Reject missing/wrong routing; compare credential-bearing messages at each boundary.

    Fresh mock response IDs must survive the round trip. Request/response counts
    must agree; retries, caching, fallbacks, or extra traffic invalidate a negative.
    A mutation is a boundary observation, never a detector-invocation event.
    """
    sent = read_log(capture.request_log)
    received = read_log(directory / "requests.jsonl")
    raw = read_log(directory / "responses.jsonl")
    returned = read_log(capture.response_log)
    if not sent or not (len(sent) == len(received) == len(raw) == len(returned)):
        raise ValueError("Gateway/mock request and response counts differ; upstream routing is unverified.")
    mutations = []
    for before, after, upstream, downstream in zip(sent, received, raw, returned):
        if upstream["status"] != 200 or downstream["status"] != 200:
            raise ValueError("The gateway round trip did not complete successfully.")
        if json.loads(upstream["body"])["id"] != json.loads(downstream["body"]).get("id"):
            raise ValueError("Gateway reply does not identify this run's scripted upstream response.")
        incoming = json.loads(before["body"])["messages"]
        forwarded = json.loads(after["body"])["messages"]
        # Match roles and tool-call IDs as well as turn counts; unrelated traffic
        # cannot demonstrate mutation of this conversation.
        identity = lambda messages: [(item["role"], item.get("tool_call_id")) for item in messages]
        if identity(incoming) != identity(forwarded):
            raise ValueError("Gateway changed the conversation structure; mutation comparison is unavailable.")
        matches = occurrences(incoming, value)
        if matches and not occurrences(forwarded, value):
            mutations.append({"request_id": before["request_id"], "incoming_matches": matches,
                              "before": str(capture.request_log), "after": str(directory / "requests.jsonl"),
                              "boundary": "client_attempt_to_mock_received", "detector_invocation_verified": False})
    return mutations
