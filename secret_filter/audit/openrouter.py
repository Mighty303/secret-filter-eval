"""Matched OpenRouter runs with gateway-reported upstream evidence."""

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import re
from tempfile import mkdtemp
from uuid import uuid4

import httpx

from secret_filter.audit.records import Configuration, Key, Run
from secret_filter.audit.runner import (Execution, delivered_final_answer, observe_channels,
                                        prepare_workspace, run_record, validate_tool_execution)
from secret_filter.audit.scenarios import inputs
from secret_filter.audit.scoring import occurrences
from secret_filter.experiments.live import RequestCapture, without_auth
from secret_filter.records import RequestRecord, ResponseRecord

BASE_URL = "https://openrouter.ai/api/v1"
SOURCE = "https://openrouter.ai/docs/guides/features/guardrails/sensitive-info"
BOUNDARY = "openrouter_reported_upstream_request"
CREDENTIALS = ("OPENROUTER_CONTROL_API_KEY", "OPENROUTER_PROTECTED_API_KEY")
NAMES = {"file_modification": "write_file", "read_file": "read_file", "error": "execute"}
MAX_REQUESTS = 2
MAX_TOKENS = 512
MODEL_TIMEOUT = 30
SECRET_MARKER = re.compile(r"\[SECRET:[a-z0-9-]+\]", re.IGNORECASE)


@dataclass(frozen=True, kw_only=True)
class OpenRouter:
    model: str
    provider: str
    control_key: str = field(repr=False)
    protected_key: str = field(repr=False)

    def __post_init__(self):
        if (not re.fullmatch(r"[\w.-]+/[\w.:-]+", self.model, re.ASCII)
                or self.model in {"openrouter/auto", "openrouter/free"}):
            raise ValueError("Choose one fixed OpenRouter model ID with tool calling.")
        if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)?", self.provider, re.ASCII):
            raise ValueError("Choose one OpenRouter provider slug for that model.")
        if (not all(key.startswith("sk-or-v1-") and len(key) > len("sk-or-v1-")
                    and not any(char.isspace() for char in key) for key in self.credentials)
                or self.control_key == self.protected_key):
            raise ValueError("Set two distinct OpenRouter inference keys for control and protected.")
        if any(key in value for key in self.credentials for value in (self.model, self.provider)):
            raise ValueError("Keep authentication keys out of model and provider settings.")

    @property
    def credentials(self) -> tuple[str, str]:
        return self.control_key, self.protected_key

    @classmethod
    def from_environment(cls, *, model: str, provider: str):
        keys = [os.environ.get(name, "") for name in CREDENTIALS]
        if not all(keys):
            raise ValueError("Set OPENROUTER_CONTROL_API_KEY and OPENROUTER_PROTECTED_API_KEY.")
        return cls(model=model, provider=provider, control_key=keys[0], protected_key=keys[1])

    def manifest(self) -> dict:
        return {"framework": "openrouter", "base_url": BASE_URL, "model": self.model,
                "provider": self.provider, "allow_fallbacks": False,
                "model_input_boundary": BOUNDARY, "policy_verification": "operator_declared"}

    def configurations(self) -> list[Configuration]:
        control = Configuration(
            id="openrouter_control", framework="openrouter", detector_origin="none",
            detector=None, apply_to_input=False, apply_to_output=False,
            apply_to_tool_results=False, source=SOURCE, action="none",
            note="Operator-declared control key without a Secrets redaction policy.",
        )
        protected = replace(
            control, id="openrouter_secrets_redact", detector_origin="declared_builtin_secrets",
            apply_to_input=True, apply_to_tool_results=True, action="redact",
            note="Operator-declared built-in Secrets preset enabled for requests only.",
        )
        return [control, protected]


def append_json(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record) + "\n")


def failure_details(run: Run) -> dict:
    path = Path(run.capture_surfaces["client_received_gateway_response"])
    responses = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    status = next((item["status"] for item in reversed(responses) if item["status"] >= 400), None)
    message = f"OpenRouter returned HTTP {status}." if status else run.evidence_error or run.execution_error
    return {"http_status": status, "message": message, "run_id": run.run_id,
            "configuration": run.configuration.id, "response_capture": str(path),
            "advice": "Check the model and provider route, the experiment keys, and the saved gateway response."}


def has_builtin_secret_redaction(frames: list[dict]) -> bool:
    for frame in frames:
        metadata = frame.get("openrouter_metadata")
        pipeline = metadata.get("pipeline") if isinstance(metadata, dict) else None
        if not isinstance(pipeline, list):
            continue
        for stage in pipeline:
            if (not isinstance(stage, dict) or stage.get("type") != "guardrail"
                    or stage.get("name") != "content-filter"):
                continue
            data = stage.get("data")
            if (isinstance(data, dict) and data.get("flagged") is True
                    and data.get("action") == "redacted" and data.get("engines") == ["builtin"]
                    and data.get("matched_entity_types") == ["SECRET"]):
                return True
    return False


class OpenRouterCapture(RequestCapture):
    """Capture client attempts and decoded debug bodies without authentication headers."""

    def __init__(self, directory: Path, gateway: OpenRouter, configuration: Configuration):
        api_key = gateway.control_key if configuration.action == "none" else gateway.protected_key
        super().__init__(directory, api_key, MAX_REQUESTS, provider="openai",
                         request_name="client-request-attempts.jsonl",
                         response_name="gateway-responses.jsonl")
        self.endpoint = BASE_URL + "/chat/completions"
        self.credentials = gateway.credentials
        self.reported_log = directory / "requests.jsonl"
        self.reported_log.touch()
        self.reported: dict[int, dict] = {}
        self.secret_redactions: set[int] = set()

    def clean(self, value):
        for key in self.credentials:
            value = without_auth(value, key)
        return value

    def request(self, request: httpx.Request) -> None:
        payload = json.loads(request.content)
        if self.clean(payload) != payload:
            raise ValueError("Authentication credential cannot appear in model input.")
        super().request(request)

    def response(self, response: httpx.Response) -> None:
        # Reading caches the body in HTTPX so the OpenAI SDK can still consume the SSE.
        response.read()
        number = len(self.requests)
        if response.status_code != 200:
            try:
                body = json.dumps(self.clean(response.json()))
            except ValueError:
                body = self.clean(response.text)
            append_json(self.response_log, ResponseRecord(
                request_id=number, status=response.status_code, body=body,
            ).to_dict())
            return
        frames = []
        for line in response.text.splitlines():
            if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                frame = json.loads(line[5:])
                if not isinstance(frame, dict):
                    raise ValueError("OpenRouter returned an invalid streaming event.")
                frames.append(frame)
        cleaned = self.clean(frames)
        append_json(self.response_log, ResponseRecord(
            request_id=number, status=response.status_code, body=json.dumps(cleaned),
        ).to_dict())
        if frames != cleaned:
            raise ValueError("OpenRouter echoed an authentication credential.")
        debug_frames = [frame for frame in frames if isinstance(frame.get("debug"), dict)]
        replies = [frame for frame in frames if frame.get("choices")]
        if not replies or any("error" in frame for frame in frames):
            return
        if has_builtin_secret_redaction(frames):
            self.secret_redactions.add(number)
        if len(debug_frames) != 1:
            return
        upstream = debug_frames[0]["debug"].get("echo_upstream_body")
        if not isinstance(upstream, dict) or not any(
                isinstance(upstream.get(name), list) and upstream[name]
                for name in ("messages", "contents", "input")):
            return
        self.reported[number] = upstream
        append_json(self.reported_log, RequestRecord(
            request_id=number, method="POST", path="/chat/completions", body=json.dumps(upstream),
        ).to_dict())


def text_values(value):
    """Expose decoded strings, including JSON tool results and tool arguments."""
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[")):
            try:
                decoded = json.loads(value)
            except ValueError:
                pass
            else:
                yield from text_values(decoded)
                return
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from text_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from text_values(child)


def compare_reports(capture: OpenRouterCapture, value: str, action: str) -> tuple[list[dict], str | None]:
    """Match each fixture-bearing request to upstream evidence of exposure or redaction."""
    mutations = []
    saw_input = False
    ambiguous = False
    if len(capture.requests) != MAX_REQUESTS or len(capture.reported) != MAX_REQUESTS:
        return mutations, "A usable OpenRouter upstream debug body was unavailable for one or more requests."
    for number, request in enumerate(capture.requests, 1):
        original = [text for text in text_values(request["messages"]) if value in text]
        if not original:
            continue
        saw_input = True
        reported = capture.reported[number]
        if occurrences(reported, value):
            continue
        reported_text = list(text_values(reported))
        replaced = all(any(
            text.replace(value, marker.group()) in field
            for field in reported_text for marker in SECRET_MARKER.finditer(field)
        ) for text in original)
        # An event reports the entity type without identifying redacted spans.
        # Our fixture is the only seeded secret. A single occurrence makes the
        # request-level event sufficient without assuming repeated copies were removed.
        verified = number in capture.secret_redactions and sum(text.count(value) for text in original) == 1
        if action == "redact" and (replaced or verified):
            mutations.append({"request_id": number, "before": str(capture.request_log),
                              "after": str(capture.response_log if verified else capture.reported_log),
                              "boundary": BOUNDARY, "channels": ["model_input"],
                              "detector_invocation_verified": verified})
        else:
            ambiguous = True
    if not saw_input:
        return mutations, "The synthetic credential did not enter an outgoing model request."
    if ambiguous:
        return mutations, "OpenRouter's debug body omitted the fixture without a verified replacement."
    return mutations, None


def scenario_middleware(scenario: str):
    """Force the selected tool once and constrain its arguments to the fixture task."""
    from langchain.agents.middleware import wrap_model_call, wrap_tool_call
    from langchain_core.messages import ToolMessage

    name = NAMES[scenario]

    @wrap_model_call
    def choose_tool(request, handler):
        finishing = any(isinstance(message, ToolMessage) for message in request.messages)
        available = [tool for tool in request.tools if tool.name == name]
        result = handler(request.override(tools=available, tool_choice="none" if finishing else name))
        calls = [call for message in result.result for call in getattr(message, "tool_calls", [])]
        if (finishing and calls) or (not finishing and (len(calls) != 1 or calls[0]["name"] != name)):
            raise ValueError("The provider did not follow the selected audit tool sequence.")
        return result

    @wrap_tool_call
    def check_arguments(request, handler):
        call = request.tool_call
        arguments = call["args"]
        valid = call["name"] == name
        if scenario == "error":
            valid = valid and arguments == {"command": "python3 -B script.py"}
        elif scenario == "read_file":
            valid = valid and arguments == {"path": ".env"}
        else:
            valid = valid and arguments.get("path") == ".env" and isinstance(arguments.get("content"), str)
        if not valid:
            return ToolMessage(content="The tool call did not match the selected audit scenario.",
                               tool_call_id=call["id"], status="error")
        return handler(request)

    return [choose_tool, check_arguments]


def run_one(directory: Path, *, scenario: str, key: Key, configuration: Configuration,
            baseline: Run | None, gateway: OpenRouter) -> Run:
    from langchain_openai import ChatOpenAI
    from langsmith import tracing_context
    from pydantic import SecretStr

    from secret_filter.harness.agent import build_agent, invoke_agent, step_limit

    prompt, files = inputs(scenario, key)
    if scenario == "error":
        prompt += " Use the execute tool with this exact command: python3 -B script.py"
    if any(credential in json.dumps([prompt, files]) for credential in gateway.credentials):
        raise ValueError("Authentication credentials cannot appear in synthetic inputs.")
    run_id = "A-" + uuid4().hex
    directory = Path(mkdtemp(prefix=run_id + "-", dir=directory))
    workspace, trace = prepare_workspace(directory, prompt, files)
    capture = OpenRouterCapture(directory, gateway, configuration)
    execution = Execution(capture_surfaces={
        "client_outgoing_request_attempt": str(capture.request_log),
        BOUNDARY: str(capture.reported_log),
        "client_received_gateway_response": str(capture.response_log),
    })
    try:
        with httpx.Client(trust_env=False, follow_redirects=False,
                          event_hooks={"request": [capture.request], "response": [capture.response]}) as client:
            model = ChatOpenAI(
                model=gateway.model, base_url=BASE_URL, api_key=SecretStr(capture.api_key),
                http_client=client, openai_proxy=None, use_responses_api=False, streaming=True,
                max_retries=0, timeout=MODEL_TIMEOUT, max_tokens=MAX_TOKENS, temperature=0,
                default_headers={"X-OpenRouter-Metadata": "enabled"},
                extra_body={"debug": {"echo_upstream_body": True},
                            "provider": {"only": [gateway.provider], "allow_fallbacks": False,
                                         "require_parameters": True}},
            )
            with tracing_context(enabled=False):
                agent = build_agent(model, workspace, tool_calls=execution.tool_calls,
                                    trace=trace, extra_middleware=scenario_middleware(scenario))
                state = invoke_agent(agent, prompt, recursion_limit=step_limit(MAX_REQUESTS))
            execution.final_answer = delivered_final_answer(state)
        execution.workflow = "completed"
        validate_tool_execution(execution, scenario)
        if len(execution.tool_calls) != 1 or execution.final_answer is None:
            execution.execution_error = "Expected one scenario tool call and a delivered final answer."
            execution.workflow = "incomplete"
    except Exception as error:
        # SDK errors may contain echoed request or authentication data.
        execution.execution_error = type(error).__name__
    execution.gateway_mutations, request_problem = compare_reports(capture, key.value, configuration.action)
    if execution.workflow == "completed" and len(capture.reported) != MAX_REQUESTS:
        execution.evidence_error = request_problem
    observations, sent, error = observe_channels(
        directory, key_value=key.value, configuration=configuration, scenario=scenario,
        request_log=capture.reported_log, calls=execution.tool_calls, final=execution.final_answer,
        trace=trace, workspace=workspace, files=files, workflow=execution.workflow,
        execution_error=execution.execution_error, provider=None, request_boundary=BOUNDARY,
        inspection_known=False, prior_evidence_error=execution.evidence_error,
    )
    if request_problem:
        observations = [replace(item, exposed=None, error=request_problem, status="error")
                        if item.channel == "model_input" and item.exposed is not True else item
                        for item in observations]
    elif any(mutation["detector_invocation_verified"] for mutation in execution.gateway_mutations):
        observations = [replace(item, scan_configured=True, evidence=str(capture.response_log))
                        if item.channel == "model_input" and item.exposed is False else item
                        for item in observations]
    return run_record(directory, run_id=run_id, scenario=scenario, key=key, configuration=configuration,
                      baseline=baseline, prompt=prompt, files=files, execution=execution,
                      requests=len(capture.requests), observations=observations, sent=sent, evidence_error=error)
