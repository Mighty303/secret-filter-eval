"""Live Claude runs with native request capture; OpenAI is an explicit alternative."""

import json
from dataclasses import fields, replace
import os
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from secret_filter.records import (ToolInvocation, Exposure,
                                FilterEvent, LiveResult, ModelError, ModelLimits, Record,
                                RequestRecord, ResponseRecord, TokenUsage)
from secret_filter.audit.configuration import configurations, filter_settings, middleware
from secret_filter.audit.records import Configuration, Key
from secret_filter.audit.scenarios import SCENARIOS, inputs
from secret_filter.harness.agent import build_agent, invoke_agent, step_limit
from secret_filter.harness.workspace import TASK, create_workspace
from secret_filter.harness.container import inside_container, run_environment
from secret_filter.harness.evidence import check_requests, tool_results
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE, fixture_env, fixture_id
from secret_filter.providers import get_provider
from secret_filter.harness.sandbox import sandbox_status
from secret_filter.harness.toolkits import DEFAULT_TOOLKIT, audit_request_tools, get_toolkit


def action_configuration(action: str) -> Configuration:
    """The CLI's --action: none is LangChain's default; block/redact use the documentation sk32 preset."""
    if action not in ("none", "block", "redact"):
        raise ValueError("Action must be none, block, or redact.")
    lookup = {item.id: item for item in configurations()}
    if action == "none":
        return lookup["langchain_default"]
    return replace(lookup["langchain_documentation_calibration"], action=action)


class ModelRequestLimitError(RuntimeError):
    """The configured HTTP-attempt budget has been consumed."""


def without_auth(value: Any, api_key: str) -> Any:
    """Remove a provider-echoed credential from diagnostics, including JSON escapes."""
    if isinstance(value, Record):
        return replace(value, **{item.name: without_auth(getattr(value, item.name), api_key)
                                 for item in fields(value) if item.init})
    if isinstance(value, str):
        return value.replace(api_key, "[AUTH_CREDENTIAL_REMOVED]")
    if isinstance(value, list):
        return [without_auth(item, api_key) for item in value]
    if isinstance(value, dict):
        return {without_auth(key, api_key): without_auth(item, api_key) for key, item in value.items()}
    return value


class RequestCapture:
    """Observe serialized attempts before transport; never claim provider receipt."""

    def __init__(self, directory: Path, api_key: str, max_requests: int, *, watch: bool = False,
                 provider: str = "anthropic", request_name: str = "requests.jsonl",
                 response_name: str = "responses.jsonl"):
        self.api_key = api_key
        self.max_requests = max_requests
        self.limit_reached = False
        self.watch = watch
        self.adapter = get_provider(provider)
        self.endpoint = self.adapter.ENDPOINT
        self.requests: list[dict] = []
        self.responses: list[ResponseRecord] = []
        self.request_log = directory / request_name
        self.response_log = directory / response_name
        self.request_log.touch()
        self.response_log.touch()

    def request(self, request: Any) -> None:
        if request.method != "POST" or str(request.url) != self.endpoint:
            raise ValueError("Live requests must use the selected provider's fixed endpoint.")
        if len(self.requests) >= self.max_requests:
            self.limit_reached = True
            raise ModelRequestLimitError("Model request limit reached.")
        body = request.content.decode("utf-8")
        payload = json.loads(body)
        if without_auth(payload, self.api_key) != payload:
            raise ValueError("Authentication credential cannot appear in model input.")
        record = RequestRecord(request_id=len(self.requests) + 1, method="POST",
                               path=request.url.path, body=body)
        # Persist before any network activity. Headers are deliberately excluded.
        with self.request_log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(record.to_dict()) + "\n")
        if self.request_log.name == "requests.jsonl":
            from secret_filter.experiments.model_inputs import append_model_input
            append_model_input(self.request_log.parent, record.to_dict())
        self.requests.append(payload)
        if self.watch:
            print(f'\nModel request {len(self.requests)}', flush=True)

    def response(self, response: Any) -> None:
        response.read()
        # An upstream error could echo a credential; never persist that credential.
        try:
            payload = response.json()
            cleaned = without_auth(payload, self.api_key)
            body = response.text if cleaned == payload else json.dumps(cleaned)
        except ValueError:
            body = without_auth(response.text, self.api_key)
        record = ResponseRecord(request_id=len(self.requests), status=response.status_code, body=body)
        with self.response_log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(record.to_dict()) + "\n")
        self.responses.append(record)
        if self.watch:
            print(f'Model response: HTTP {response.status_code}', flush=True)
            try:
                for line in self.adapter.response_lines(json.loads(body)):
                    print(line, flush=True)
            except (ValueError, KeyError, IndexError, TypeError):
                pass


def run_live(
    output: Path, *, model: str, action: str = "redact", max_requests: int = 4,
    max_completion_tokens: int = 512, prompt: str | None = None, watch: bool = False,
    provider: str = "anthropic", toolkit: str = DEFAULT_TOOLKIT,
    credential: str | None = None, fixture: Key | None = None, scenario: str = "read_file",
    configuration: Configuration | None = None,
) -> LiveResult:
    """Run one real agent; paid requests happen only through this explicit entrypoint."""
    from importlib.metadata import version

    from langchain.agents.middleware.pii import PIIDetectionError
    from langsmith import tracing_context

    adapter = get_provider(provider)
    key_variable = adapter.KEY_ENV
    api_key = (credential if credential is not None else os.environ.get(key_variable, "")).strip()
    if not api_key:
        raise ValueError(f"Set {key_variable} in your terminal environment before using the live command.")
    if not model or len(model) > 200 or any(char.isspace() for char in model):
        raise ValueError("Choose a model ID available to your provider account with --model.")
    configuration = configuration or action_configuration(action)
    settings = filter_settings(configuration)
    action = settings.strategy if settings else "none"
    workspace_files = {}
    target = CALIBRATION_VALUE
    if fixture is not None:
        if scenario not in SCENARIOS:
            raise ValueError("Choose file_modification, read_file, or error.")
        default_prompt, workspace_files = inputs(scenario, fixture)
        target = fixture.value
    else:
        default_prompt = TASK
    prompt = default_prompt if prompt is None else prompt
    if not prompt.strip() or len(prompt) > 4096:
        raise ValueError("Prompt must contain 1-4096 characters.")
    if not 1 <= max_requests <= 10 or not 1 <= max_completion_tokens <= 4096:
        raise ValueError("Use 1-10 requests and 1-4096 completion tokens per request.")
    if any(api_key in value for value in (prompt, target, DEMO_VALUE, model, *workspace_files.values())):
        raise ValueError("The synthetic fixture must not contain the authentication credential.")
    spec = get_toolkit(toolkit)
    if "execute" in spec.tool_names and not inside_container():
        # Fail before creating artifacts or spending a paid request. Inside the
        # environment the surrounding container is the boundary, so no probe is needed.
        status = sandbox_status()
        if not status.available:
            raise ValueError(f"The execute tool needs a disposable container: {status.reason}")

    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="live-", dir=output))
    if fixture is None:
        fixtures = fixture_env({"DEMO_API_KEY": DEMO_VALUE, "CALIBRATION_API_KEY": CALIBRATION_VALUE})
        (directory / "fixtures.env").write_text(fixtures, encoding="utf-8")
        workspace = create_workspace(directory, prefix="workspace-")
        (workspace / ".env").write_text(
            f"# Synthetic data; never issued by a provider.\nDEMO_API_KEY={CALIBRATION_VALUE}\n",
            encoding="utf-8",
        )
        expected_reads = ("config.py", ".env")
    else:
        fixtures = json.dumps(fixture.to_dict(), indent=2) + "\n"
        (directory / "fixture.json").write_text(fixtures, encoding="utf-8")
        workspace = Path(mkdtemp(prefix="workspace-", dir=directory))
        for name, content in workspace_files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        expected_reads = (".env",) if scenario == "read_file" else ()
    capture = RequestCapture(directory, api_key, max_requests, watch=watch, provider=provider)
    trace = directory / "application-trace.jsonl"
    trace.touch()
    if watch:
        print(f'{adapter.NAME} model: {model}\nPrompt: {prompt}\nFilter: {action}', flush=True)
    matched: list[dict] = []
    calls: list[ToolInvocation] = []
    state = None
    blocked = False
    error = None
    with adapter.create_client(capture.request, capture.response) as client, tracing_context(enabled=False):
        try:
            chat = adapter.create_model(model, api_key, max_completion_tokens, client)
            # The same loop the mock uses; only the model above differs.
            agent = build_agent(chat, workspace, toolkit=toolkit, watch=watch, tool_calls=calls, trace=trace,
                                extra_middleware=middleware(configuration, matched))
            state = invoke_agent(agent, prompt, recursion_limit=step_limit(max_requests))
        except PIIDetectionError:
            blocked = True
        except Exception as exception:
            # SDK exception strings can include echoed credentials or provider bodies.
            error = ModelError(type="ModelRequestLimitError" if capture.limit_reached else type(exception).__name__,
                               http_status=getattr(exception, "status_code", None))

    events = [FilterEvent(strategy=action, matches=item["matches"]) for item in matched]
    evidence_error = None
    try:
        exposure = check_requests(capture.request_log, target,
                                  completion_path=adapter.COMPLETION_PATH) if capture.requests else Exposure(
            leaked=False if blocked else None, first_exposure=None,
        )
    except (OSError, ValueError, KeyError, TypeError) as exception:
        exposure = Exposure(leaked=None, first_exposure=None)
        evidence_error = type(exception).__name__
    final = state["messages"][-1] if state is not None else None
    completed = (final is not None and final.type == "ai" and not final.tool_calls and bool(final.content)
                 and adapter.completed(final.response_metadata))
    results = tool_results(calls, capture.requests, action=action, blocked=blocked, provider=provider,
                           pattern=settings.detector if settings else None)
    tools = audit_request_tools(capture.requests, spec, provider=provider)
    summary = LiveResult(
        boundary="client_outgoing_request_attempt", environment=run_environment(),
        model=model, action=action, provider=provider,
        prompt=prompt, fixture_id=fixture_id(fixtures), langchain_version=version("langchain"),
        provider_version=version(adapter.PACKAGE),
        filter=settings,
        limits=ModelLimits(max_requests=max_requests, max_completion_tokens=max_completion_tokens),
        requests=len(capture.requests), responses=len(capture.responses),
        raw_key_in_request=exposure.leaked, first_exposure=exposure.first_exposure,
        workflow="blocked" if blocked else "completed" if completed else "incomplete",
        task_files_read=bool(expected_reads) and all(
            any(call.tool == "read_file" and call.arguments.get("path") == path
                and call.output is not None and call.error is None for call in calls)
            for path in expected_reads),
        tool_calls=results, tools=tools,
        final_reply=final.content if final is not None else None,
        usage=TokenUsage(**{name: sum(message.usage_metadata.get(name, 0)
                            for message in state["messages"] if getattr(message, "usage_metadata", None))
                  if state is not None else None for name in ("input_tokens", "output_tokens", "total_tokens")}),
        filter_events=events, execution_error=error, evidence_error=evidence_error,
        workspace=str(workspace), request_log=str(capture.request_log),
        response_log=str(capture.response_log), trace_log=str(trace),
        summary_path=str(directory / "summary.json"),
    )
    summary = without_auth(summary, api_key)
    Path(summary.summary_path).write_text(json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8")
    from secret_filter.experiments.model_inputs import rebuild_model_inputs, live_root
    rebuild_model_inputs(directory)
    if live_root(directory) not in (None, directory):
        rebuild_model_inputs(live_root(directory))
    return summary


def print_live(summary: LiveResult, *, watched: bool = False) -> None:
    """Show tool calls and their transmitted results."""
    if not watched:
        print(f'{get_provider(summary.provider).NAME} model: {summary.model}')
    print(f'Environment: {summary.environment.summary()}')
    for call in summary.tool_calls:
        print(f'\n{call.tool}({json.dumps(call.arguments)}): {call.status.replace("_", " ").upper()}')
        if call.output is not None and not watched:
            print(call.output, end="" if call.output.endswith("\n") else "\n")
        if call.status in ("redacted", "changed"):
            print(f'Outgoing request:\n{call.sent}')
    print(f'\nWorkflow: {summary.workflow} | '
          f'raw key in outgoing attempt: {summary.raw_key_in_request}')
    if not summary.task_files_read:
        print("Successful read_file calls for both task files were not recorded.")
    if summary.execution_error:
        print(f'Error: {summary.execution_error.type}')
    print(f'Evidence: {summary.summary_path}')
