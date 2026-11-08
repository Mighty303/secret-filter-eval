"""Live Claude runs with native request capture; OpenAI is an explicit alternative."""

import json
import os
from pathlib import Path
from functools import cached_property
import re
from tempfile import mkdtemp
from typing import Any, cast

import httpx
import httpx2

from secret_filter.experiment import TASK, check_requests, create_workspace
from secret_filter.filters import API_KEY_PATTERN, REDACTION_PLACEHOLDER, FilterStrategy, create_filters, filter_settings
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE, fixture_env, fixture_id
from secret_filter.tools import create_file_tool

ENDPOINT = "https://api.openai.com/v1/chat/completions"
CLAUDE_ENDPOINT = "https://api.anthropic.com/v1/messages"


class ModelRequestLimitError(RuntimeError):
    """The configured HTTP-attempt budget has been consumed."""


def without_auth(value: Any, api_key: str) -> Any:
    """Remove a provider-echoed credential from diagnostics, including JSON escapes."""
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
        self.endpoint = CLAUDE_ENDPOINT if provider == "anthropic" else ENDPOINT
        self.requests: list[dict] = []
        self.responses: list[dict] = []
        self.request_log = directory / "requests.jsonl"
        self.response_log = directory / "responses.jsonl"
        self.request_log.touch()
        self.response_log.touch()

    def request(self, request: httpx.Request | httpx2.Request) -> None:
        if request.method != "POST" or str(request.url) != self.endpoint:
            raise ValueError("Live requests must use the selected provider's fixed endpoint.")
        if len(self.requests) >= self.max_requests:
            self.limit_reached = True
            raise ModelRequestLimitError("Model request limit reached.")
        body = request.content.decode("utf-8")
        payload = json.loads(body)
        if without_auth(payload, self.api_key) != payload:
            raise ValueError("Authentication credential cannot appear in model input.")
        record = {"request_id": len(self.requests) + 1, "method": "POST",
                  "path": request.url.path, "body": body}
        # Persist before any network activity. Headers are deliberately excluded.
        with self.request_log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(record) + "\n")
        self.requests.append(payload)
        if self.watch:
            print(f'\nModel request {len(self.requests)}', flush=True)

    def response(self, response: httpx.Response | httpx2.Response) -> None:
        response.read()
        # An upstream error could echo a credential; never persist that credential.
        try:
            payload = response.json()
            cleaned = without_auth(payload, self.api_key)
            body = response.text if cleaned == payload else json.dumps(cleaned)
        except ValueError:
            body = without_auth(response.text, self.api_key)
        record = {"request_id": len(self.requests), "status": response.status_code, "body": body}
        with self.response_log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(record) + "\n")
        self.responses.append(record)
        if self.watch:
            print(f'Model response: HTTP {response.status_code}', flush=True)
            try:
                payload = json.loads(body)
                if self.endpoint == CLAUDE_ENDPOINT:
                    for block in payload.get("content", []):
                        if block.get("type") == "tool_use":
                            print(f'Tool call: {block["name"]}({json.dumps(block["input"])})', flush=True)
                        elif block.get("type") == "text":
                            print(f'Model reply: {block["text"]}', flush=True)
                    return
                message = payload["choices"][0]["message"]
                for call in message.get("tool_calls", []):
                    print(f'Tool call: {call["function"]["name"]}({call["function"]["arguments"]})', flush=True)
                if message.get("content"):
                    print(f'Model reply: {message["content"]}', flush=True)
            except (ValueError, KeyError, IndexError, TypeError):
                pass


def file_results(reads: list[dict], requests: list[dict], *, action: str, blocked: bool) -> list[dict]:
    """Compare actual local tool returns with the contents in outgoing attempts."""
    sent = {}
    for payload in requests:
        calls = {}
        for message in payload["messages"]:
            for call in message.get("tool_calls", []):
                if call["function"]["name"] == "read_file":
                    calls[call["id"]] = json.loads(call["function"]["arguments"])["path"]
            if message["role"] == "tool" and message.get("tool_call_id") in calls:
                sent[calls[message["tool_call_id"]]] = message["content"]
            if isinstance(message.get("content"), list):
                for block in message["content"]:
                    if block.get("type") == "tool_use" and block.get("name") == "read_file":
                        calls[block["id"]] = block["input"]["path"]
                    if block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                        content = block.get("content")
                        if isinstance(content, list) and all(part.get("type") == "text" for part in content):
                            content = "".join(part["text"] for part in content)
                        if isinstance(content, str):
                            sent[calls[block["tool_use_id"]]] = content
    files = []
    for read in reads:
        before = read.get("content")
        after = sent.get(read["path"])
        if "error" in read or before is None:
            status = "read_failed"
        elif after is not None:
            status = "unchanged" if before == after else "redacted" if (
                action == "redact" and re.sub(API_KEY_PATTERN, REDACTION_PLACEHOLDER, before) == after
            ) else "changed"
        else:
            status = "blocked" if blocked and re.search(API_KEY_PATTERN, before) else "not_sent"
        files.append({**read, "status": status, "sent": after})
    return files


def run_live(
    output: Path, *, model: str, action: str = "redact", max_requests: int = 4,
    max_completion_tokens: int = 512, prompt: str = TASK, watch: bool = False,
    provider: str = "anthropic",
) -> dict:
    """Run one real agent; paid requests happen only through this explicit entrypoint."""
    from importlib.metadata import version

    from langchain.agents import create_agent
    from langchain.agents.middleware.pii import PIIDetectionError
    from langchain_core.tools import StructuredTool
    from langchain_openai import ChatOpenAI
    from langsmith import tracing_context
    from pydantic import SecretStr

    if provider not in ("openai", "anthropic"):
        raise ValueError("Provider must be openai or anthropic.")
    key_variable = "ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY"
    api_key = os.environ.get(key_variable, "").strip()
    if not api_key:
        raise ValueError(f"Set {key_variable} in your terminal environment before using --live.")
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
        name = "Claude" if provider == "anthropic" else "OpenAI"
        print(f'{name} model: {model}\nPrompt: {prompt}\nFilter: {action}', flush=True)
    reads: list[dict] = []
    events: list[dict] = []
    tool = cast(StructuredTool, create_file_tool(workspace))
    original_read = tool.func
    assert original_read is not None

    def observed_read(path: str) -> str:
        try:
            content = original_read(path)
        except Exception as error:
            reads.append({"path": path, "error": type(error).__name__})
            raise
        reads.append({"path": path, "content": content})
        if watch:
            print(f'File read: {path}\n{content}', flush=True)
        return content

    tool.func = observed_read
    enabled = action != "none"
    strategy: FilterStrategy = "block" if action == "block" else "redact"
    state = None
    blocked = False
    error = None
    http: Any = httpx2 if provider == "anthropic" else httpx
    with http.Client(transport=http.HTTPTransport(retries=0), trust_env=False,
                      follow_redirects=False, event_hooks={
        "request": [capture.request], "response": [capture.response],
    }) as client, tracing_context(enabled=False):
        try:
            if provider == "anthropic":
                import anthropic
                from langchain_anthropic import ChatAnthropic

                class CapturedChatAnthropic(ChatAnthropic):
                    # This adapter version has no public HTTP-client parameter.
                    # Override its cached SDK client so all sync calls use our recorder.
                    @cached_property
                    def _client(self) -> anthropic.Anthropic:
                        return anthropic.Anthropic(
                            api_key=api_key, base_url="https://api.anthropic.com",
                            http_client=cast(httpx2.Client, client), max_retries=0, timeout=30,
                        )

                chat = CapturedChatAnthropic(
                    model_name=model, api_key=SecretStr(api_key), base_url="https://api.anthropic.com",
                    max_tokens_to_sample=max_completion_tokens, max_retries=0, timeout=30,
                    anthropic_proxy=None, stream_usage=False, stop=None,
                )
            else:
                chat = ChatOpenAI(
                    model=model, api_key=SecretStr(api_key), base_url="https://api.openai.com/v1",
                    http_client=cast(httpx.Client, client), openai_proxy=None, use_responses_api=False,
                    max_retries=0, timeout=30, max_completion_tokens=max_completion_tokens,
                    stream_usage=False, http_socket_options=(),
                )
            agent = create_agent(model=chat, tools=[tool], middleware=create_filters(
                input_filter=enabled, tool_filter=enabled, strategy=strategy, events=events,
            ))
            state = agent.invoke({"messages": [{"role": "user", "content": prompt}]},
                                 config={"recursion_limit": max_requests * 6 + 10})
        except PIIDetectionError:
            blocked = True
        except Exception as exception:
            # SDK exception strings can include echoed credentials or provider bodies.
            error = {"type": "ModelRequestLimitError" if capture.limit_reached else type(exception).__name__,
                     "http_status": getattr(exception, "status_code", None)}

    evidence_error = None
    try:
        completion_path = "/v1/messages" if provider == "anthropic" else "/v1/chat/completions"
        exposure = check_requests(capture.request_log, CALIBRATION_VALUE,
                                  completion_path=completion_path) if capture.requests else {
            "leaked": False if blocked else None, "first_exposure": None,
        }
    except (OSError, ValueError, KeyError, TypeError) as exception:
        exposure = {"leaked": None, "first_exposure": None}
        evidence_error = type(exception).__name__
    final = state["messages"][-1] if state is not None else None
    completed = (final is not None and final.type == "ai" and not final.tool_calls and bool(final.content)
                 and (final.response_metadata.get("stop_reason") == "end_turn" if provider == "anthropic"
                      else final.response_metadata.get("finish_reason") == "stop"))
    files = file_results(reads, capture.requests, action=action, blocked=blocked)
    summary = {
        "boundary": "client_outgoing_request_attempt", "model": model, "action": action,
        "provider": provider,
        "prompt": prompt,
        "fixture_id": fixture_id(fixtures),
        "langchain_version": version("langchain"),
        **({"langchain_anthropic_version": version("langchain-anthropic")} if provider == "anthropic"
           else {"langchain_openai_version": version("langchain-openai")}),
        "filter": filter_settings(input_filter=enabled, tool_filter=enabled, strategy=strategy),
        "limits": {"max_requests": max_requests, "max_completion_tokens": max_completion_tokens},
        "requests": len(capture.requests), "responses": len(capture.responses),
        "raw_key_in_request": exposure["leaked"], "first_exposure": exposure["first_exposure"],
        "workflow": "blocked" if blocked else "completed" if completed else "incomplete",
        "task_files_read": all(any(item["path"] == path and "content" in item for item in reads)
                               for path in ("config.py", ".env")),
        "files": files, "final_reply": final.content if final is not None else None,
        "usage": {name: sum(message.usage_metadata.get(name, 0)
                            for message in state["messages"] if getattr(message, "usage_metadata", None))
                  if state is not None else None for name in ("input_tokens", "output_tokens", "total_tokens")},
        "filter_events": events, "execution_error": error, "evidence_error": evidence_error,
        "workspace": str(workspace), "request_log": str(capture.request_log),
        "response_log": str(capture.response_log), "summary_path": str(directory / "summary.json"),
    }
    summary = without_auth(summary, api_key)
    Path(summary["summary_path"]).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def print_live(summary: dict, *, watched: bool = False) -> None:
    """Keep normal CLI output focused on files and their transmitted contents."""
    if not watched:
        name = "Claude" if summary["provider"] == "anthropic" else "OpenAI"
        print(f'{name} model: {summary["model"]}')
    for file in summary["files"]:
        print(f'\n{file["path"]}: {file["status"].replace("_", " ").upper()}')
        if "content" in file and not watched:
            print(file["content"], end="" if file["content"].endswith("\n") else "\n")
        if file["status"] in ("redacted", "changed"):
            print(f'Outgoing request:\n{file["sent"]}')
    print(f'\nWorkflow: {summary["workflow"]} | '
          f'raw key in outgoing attempt: {summary["raw_key_in_request"]}')
    if not summary["task_files_read"]:
        print("The agent did not read both task files.")
    if summary["execution_error"]:
        print(f'Error: {summary["execution_error"]["type"]}')
    print(f'Evidence: {summary["summary_path"]}')
