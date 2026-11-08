"""Live Claude runs with native request capture; OpenAI is an explicit alternative."""

import json
from dataclasses import fields, replace
import os
from pathlib import Path
import re
from tempfile import mkdtemp
from typing import Any, cast

from secret_filter.records import (CommandResult, CommandRun, Exposure, FileRead, FileResult,
                                FilterEvent, LiveResult, ModelError, ModelLimits, Record,
                                RequestRecord, ResponseRecord, TokenUsage)
from secret_filter.harness.agent import TASK, create_workspace
from secret_filter.harness.evidence import check_requests
from secret_filter.harness.filters import API_KEY_PATTERN, REDACTION_PLACEHOLDER, FilterStrategy, create_filters, filter_settings
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE, fixture_env, fixture_id
from secret_filter.providers import get_provider
from secret_filter.harness.sandbox import create_terminal_tool, sandbox_status
from secret_filter.harness.tools import create_file_tool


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
                 provider: str = "anthropic"):
        self.api_key = api_key
        self.max_requests = max_requests
        self.limit_reached = False
        self.watch = watch
        self.adapter = get_provider(provider)
        self.endpoint = self.adapter.ENDPOINT
        self.requests: list[dict] = []
        self.responses: list[ResponseRecord] = []
        self.request_log = directory / "requests.jsonl"
        self.response_log = directory / "responses.jsonl"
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


def file_results(reads: list[FileRead], requests: list[dict], *, action: str, blocked: bool,
                 provider: str = "anthropic") -> list[FileResult]:
    """Compare actual local tool returns with the contents in outgoing attempts."""
    sent = {}
    adapter = get_provider(provider)
    for payload in requests:
        sent.update(adapter.file_contents(payload))
    files: list[FileResult] = []
    for read in reads:
        before = read.content
        after = sent.get(read.path)
        if read.error is not None or before is None:
            status = "read_failed"
        elif after is not None:
            status = "unchanged" if before == after else "redacted" if (
                action == "redact" and re.sub(API_KEY_PATTERN, REDACTION_PLACEHOLDER, before) == after
            ) else "changed"
        else:
            status = "blocked" if blocked and re.search(API_KEY_PATTERN, before) else "not_sent"
        files.append(FileResult(path=read.path, content=before, error=read.error, status=status, sent=after))
    return files


def command_results(commands: list[CommandRun], requests: list[dict], *, action: str, blocked: bool,
                    provider: str = "anthropic") -> list[CommandResult]:
    """Compare actual container output with the content in outgoing attempts."""
    sent = {}
    adapter = get_provider(provider)
    for payload in requests:
        sent.update(adapter.command_contents(payload))
    results: list[CommandResult] = []
    for run in commands:
        before = run.stdout
        after = sent.get(run.command)
        if run.error is not None or run.timed_out or run.exit_code != 0:
            status = "command_failed"
        elif after is not None:
            status = "unchanged" if before == after else "redacted" if (
                action == "redact" and re.sub(API_KEY_PATTERN, REDACTION_PLACEHOLDER, before) == after
            ) else "changed"
        else:
            status = "blocked" if blocked and re.search(API_KEY_PATTERN, before) else "not_sent"
        results.append(CommandResult(**{item.name: getattr(run, item.name) for item in fields(run)},
                                     status=status, sent=after))
    return results


def run_live(
    output: Path, *, model: str, action: str = "redact", max_requests: int = 4,
    max_completion_tokens: int = 512, prompt: str = TASK, watch: bool = False,
    provider: str = "anthropic", terminal: bool = False,
) -> LiveResult:
    """Run one real agent; paid requests happen only through this explicit entrypoint."""
    from importlib.metadata import version

    from langchain.agents import create_agent
    from langchain.agents.middleware.pii import PIIDetectionError
    from langchain_core.tools import StructuredTool
    from langsmith import tracing_context

    adapter = get_provider(provider)
    key_variable = adapter.KEY_ENV
    api_key = os.environ.get(key_variable, "").strip()
    if not api_key:
        raise ValueError(f"Set {key_variable} in your terminal environment before using the live command.")
    if not model or len(model) > 200 or any(char.isspace() for char in model):
        raise ValueError("Choose a model ID available to your provider account with --model.")
    if action not in ("none", "block", "redact"):
        raise ValueError("Action must be none, block, or redact.")
    if not prompt.strip() or len(prompt) > 4096:
        raise ValueError("Prompt must contain 1-4096 characters.")
    if not 1 <= max_requests <= 10 or not 1 <= max_completion_tokens <= 4096:
        raise ValueError("Use 1-10 requests and 1-4096 completion tokens per request.")
    if any(api_key in value for value in (prompt, CALIBRATION_VALUE, DEMO_VALUE, model)):
        raise ValueError("The synthetic fixture must not contain the authentication credential.")
    if terminal:
        # Fail before creating artifacts or spending a paid request.
        status = sandbox_status()
        if not status.available:
            raise ValueError(f"The terminal tool needs a disposable container: {status.reason}")

    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="live-", dir=output))
    fixtures = fixture_env({"DEMO_API_KEY": DEMO_VALUE, "CALIBRATION_API_KEY": CALIBRATION_VALUE})
    (directory / "fixtures.env").write_text(fixtures, encoding="utf-8")
    workspace = create_workspace(directory, prefix="workspace-")
    (workspace / ".env").write_text(
        f"# Synthetic data; never issued by a provider.\nDEMO_API_KEY={CALIBRATION_VALUE}\n",
        encoding="utf-8",
    )
    capture = RequestCapture(directory, api_key, max_requests, watch=watch, provider=provider)
    if watch:
        print(f'{adapter.NAME} model: {model}\nPrompt: {prompt}\nFilter: {action}', flush=True)
    reads: list[FileRead] = []
    events: list[FilterEvent] = []
    tool = cast(StructuredTool, create_file_tool(workspace, reads=reads))
    original_read = tool.func
    assert original_read is not None

    def observed_read(path: str) -> str:
        content = original_read(path)
        if watch:
            print(f'File read: {path}\n{content}', flush=True)
        return content

    tool.func = observed_read
    tools = [tool]
    runs: list[CommandRun] = []
    if terminal:
        terminal_tool = cast(StructuredTool, create_terminal_tool(workspace, commands=runs))
        original_command = terminal_tool.func
        assert original_command is not None

        def observed_command(command: str) -> str:
            output = original_command(command)
            if watch:
                print(f'Command: {command}\n{output}', flush=True)
            return output

        terminal_tool.func = observed_command
        tools.append(terminal_tool)
    enabled = action != "none"
    strategy: FilterStrategy = "block" if action == "block" else "redact"
    state = None
    blocked = False
    error = None
    with adapter.create_client(capture.request, capture.response) as client, tracing_context(enabled=False):
        try:
            chat = adapter.create_model(model, api_key, max_completion_tokens, client)
            agent = create_agent(model=chat, tools=tools, middleware=create_filters(
                input_filter=enabled, tool_filter=enabled, strategy=strategy, events=events,
            ))
            state = agent.invoke({"messages": [{"role": "user", "content": prompt}]},
                                 config={"recursion_limit": max_requests * 6 + 10})
        except PIIDetectionError:
            blocked = True
        except Exception as exception:
            # SDK exception strings can include echoed credentials or provider bodies.
            error = ModelError(type="ModelRequestLimitError" if capture.limit_reached else type(exception).__name__,
                               http_status=getattr(exception, "status_code", None))

    evidence_error = None
    try:
        exposure = check_requests(capture.request_log, CALIBRATION_VALUE,
                                  completion_path=adapter.COMPLETION_PATH) if capture.requests else Exposure(
            leaked=False if blocked else None, first_exposure=None,
        )
    except (OSError, ValueError, KeyError, TypeError) as exception:
        exposure = Exposure(leaked=None, first_exposure=None)
        evidence_error = type(exception).__name__
    final = state["messages"][-1] if state is not None else None
    completed = (final is not None and final.type == "ai" and not final.tool_calls and bool(final.content)
                 and adapter.completed(final.response_metadata))
    files = file_results(reads, capture.requests, action=action, blocked=blocked, provider=provider)
    commands = command_results(runs, capture.requests, action=action, blocked=blocked, provider=provider)
    summary = LiveResult(
        boundary="client_outgoing_request_attempt", model=model, action=action, provider=provider,
        prompt=prompt, fixture_id=fixture_id(fixtures), langchain_version=version("langchain"),
        provider_version=version(adapter.PACKAGE),
        filter=filter_settings(input_filter=enabled, tool_filter=enabled, strategy=strategy),
        limits=ModelLimits(max_requests=max_requests, max_completion_tokens=max_completion_tokens),
        requests=len(capture.requests), responses=len(capture.responses),
        raw_key_in_request=exposure.leaked, first_exposure=exposure.first_exposure,
        workflow="blocked" if blocked else "completed" if completed else "incomplete",
        task_files_read=all(
            any(item.path == path and item.content is not None for item in reads)
            or any(path in run.command and run.exit_code == 0 and run.stdout for run in runs)
            for path in ("config.py", ".env")),
        files=files, commands=commands, final_reply=final.content if final is not None else None,
        usage=TokenUsage(**{name: sum(message.usage_metadata.get(name, 0)
                            for message in state["messages"] if getattr(message, "usage_metadata", None))
                  if state is not None else None for name in ("input_tokens", "output_tokens", "total_tokens")}),
        filter_events=events, execution_error=error, evidence_error=evidence_error,
        workspace=str(workspace), request_log=str(capture.request_log),
        response_log=str(capture.response_log), summary_path=str(directory / "summary.json"),
    )
    summary = without_auth(summary, api_key)
    Path(summary.summary_path).write_text(json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8")
    return summary


def print_live(summary: LiveResult, *, watched: bool = False) -> None:
    """Keep normal CLI output focused on files and their transmitted contents."""
    if not watched:
        print(f'{get_provider(summary.provider).NAME} model: {summary.model}')
    for file in summary.files:
        print(f'\n{file.path}: {file.status.replace("_", " ").upper()}')
        if file.content is not None and not watched:
            print(file.content, end="" if file.content.endswith("\n") else "\n")
        if file.status in ("redacted", "changed"):
            print(f'Outgoing request:\n{file.sent}')
    for run in summary.commands:
        print(f'\n$ {run.command}: {run.status.replace("_", " ").upper()}')
        if run.stdout and not watched:
            print(run.stdout, end="" if run.stdout.endswith("\n") else "\n")
        if run.status in ("redacted", "changed"):
            print(f'Outgoing request:\n{run.sent}')
    print(f'\nWorkflow: {summary.workflow} | '
          f'raw key in outgoing attempt: {summary.raw_key_in_request}')
    if not summary.task_files_read:
        print("The agent did not read both task files.")
    if summary.execution_error:
        print(f'Error: {summary.execution_error.type}')
    print(f'Evidence: {summary.summary_path}')
