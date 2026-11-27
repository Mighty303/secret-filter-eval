"""PydanticAI agent with shared workspace tools and opt-in Harness guards."""

from dataclasses import replace
from importlib.metadata import version
import json
from pathlib import Path
from typing import TYPE_CHECKING

from secret_filter.audit.records import Configuration, Key
from secret_filter.harness.mock_model import MODEL, PLACEHOLDER_KEY
from secret_filter.harness.sandbox import bind_execute
from secret_filter.harness.tools import bind_read_file, bind_write_file
from secret_filter.records import ToolInvocation

if TYPE_CHECKING:
    from pydantic_ai.models import Model
    from pydantic_ai.run import AgentRunResult

    from secret_filter.audit.runner import Execution

FRAMEWORK = "pydanticai"
DETECTOR = "pydantic_ai_harness.guardrails.detectors.redact_secrets"
SOURCE = "https://pydantic.dev/docs/ai/harness/guardrails/#ready-made-detectors"
REQUEST_LIMIT = 2
MODEL_TIMEOUT = 10


def configurations() -> list[Configuration]:
    default = Configuration(
        id="pydanticai_default", framework=FRAMEWORK, detector_origin="default_absent",
        detector=None, apply_to_input=False, apply_to_output=False, apply_to_tool_results=False,
        source=SOURCE, action="none", note="Plain PydanticAI agent used as the matched control.",
    )
    return [default, replace(
        default, id="pydanticai_secrets_redact", detector_origin="builtin_opt_in",
        detector=DETECTOR, apply_to_input=True, apply_to_tool_results=True, action="redact",
        note="Stock Harness detector explicitly enabled for user prompts and tool results.",
    )]


def audit_configuration(configuration: Configuration, google: Key) -> dict:
    from pydantic_ai_harness.guardrails.detectors import redact_secrets

    probe = bool(configuration.detector and redact_secrets(google.value).action == "replace")
    return {**configuration.to_dict(), "pydantic_ai_version": version("pydantic-ai-slim"),
            "pydantic_ai_harness_version": version("pydantic-ai-harness"),
            "google_probe_detected": probe, "default_detector_study_eligible": False,
            "rq1_channel_isolation_eligible": probe,
            "note_on_probe": "The enabled condition uses the stock detector with its default patterns."}


def secret_guards(value: str, key_id: str, events: list[dict]):
    from pydantic_ai_harness import GuardrailResult, InputGuardrail, ToolGuardrail
    from pydantic_ai_harness.guardrails import ToolResultInfo
    from pydantic_ai_harness.guardrails.detectors import redact_secrets

    def detect(text: str, *, boundary: str, call_id: str | None = None):
        verdict = redact_secrets(text)
        if verdict.action == "replace" and value in text and value not in verdict.replacement:
            events.append({"matches": [{"key_id": key_id, "boundary": boundary, "tool_call_id": call_id}]})
        return verdict

    def guard_prompt(prompt: str):
        return detect(prompt, boundary="user_prompt")

    def guard_result(info: ToolResultInfo):
        if isinstance(info.result, str):
            return detect(info.result, boundary="tool_result", call_id=info.tool_call_id)
        if isinstance(info.result, dict):
            # The write confirmation and execute result both have flat mappings.
            # Preserve numbers and booleans so the mock sees the same tool contract.
            updated = dict(info.result)
            for name, text in info.result.items():
                if isinstance(text, str):
                    verdict = detect(text, boundary="tool_result", call_id=info.tool_call_id)
                    if verdict.action == "replace":
                        updated[name] = verdict.replacement
            if updated != info.result:
                return GuardrailResult.replace(updated)
        return GuardrailResult.allow()

    return [InputGuardrail(guard=guard_prompt), ToolGuardrail(result_guard=guard_result)]


async def run_agent(port: int, workspace: Path, trace: Path, *, prompt: str, key: Key,
                    configuration: Configuration, execution: "Execution") -> str:
    from httpx2 import AsyncClient
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

    async with AsyncClient(trust_env=False, follow_redirects=False, timeout=MODEL_TIMEOUT) as client:
        sdk = AsyncOpenAI(base_url=f"http://127.0.0.1:{port}/v1", api_key=PLACEHOLDER_KEY,
                          http_client=client, max_retries=0, timeout=MODEL_TIMEOUT)
        model = OpenAIChatModel(MODEL, provider=OpenAICompatibleProvider("local-mock", openai_client=sdk))
        result = await run_with_model(
            model, workspace, trace, prompt=prompt, target=key.value, key_id=key.id,
            configuration=configuration, tool_names=("read_file", "write_file", "execute"),
            calls=execution.tool_calls, events=execution.filter_events,
            max_requests=REQUEST_LIMIT, max_tool_calls=1,
        )
        return result.output


async def run_with_model(model: "Model", workspace: Path, trace: Path, *, prompt: str,
                         target: str, key_id: str, configuration: Configuration,
                         tool_names: list[str] | tuple[str, ...], calls: list[ToolInvocation],
                         events: list[dict], max_requests: int, max_tool_calls: int | None = None,
                         retries: int = 0, credential: str | None = None,
                         watch: bool = False) -> "AgentRunResult[str]":
    from pydantic_ai import Agent, ModelRetry, RunContext
    from pydantic_ai.usage import UsageLimits

    guards = secret_guards(target, key_id, events) if configuration.action == "redact" else []
    agent = Agent(model, capabilities=guards, retries=retries)
    read, write, run = bind_read_file(workspace), bind_write_file(workspace), bind_execute(workspace)

    def log(event: str, payload: object) -> None:
        with trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": event, "payload": payload}) + "\n")
        if watch:
            print(f"{event}: {payload}", flush=True)

    def observed(call_id: str | None, operation, **arguments):
        if call_id is None:
            raise ValueError("A tool call must have an ID.")
        if credential and (credential in call_id or any(credential in value for value in arguments.values())):
            raise ValueError("Authentication credential cannot appear in a tool call.")
        record = ToolInvocation(call_id=call_id, tool=operation.__name__, arguments=arguments)
        calls.append(record)
        log("tool_start", arguments)
        try:
            result = operation(**arguments)
        except Exception as error:
            record.error = f"{type(error).__name__}: {error}"
            if credential:
                record.error = record.error.replace(credential, "[AUTH_CREDENTIAL_REMOVED]")
            log("tool_error", record.error)
            if retries and isinstance(error, ValueError):
                raise ModelRetry(f"{record.error} Please fix the call and try again.") from None
            raise
        record.output = result if isinstance(result, str) else json.dumps(result)
        if credential:
            record.output = record.output.replace(credential, "[AUTH_CREDENTIAL_REMOVED]")
        log("tool_end", {"name": record.tool, "tool_call_id": call_id, "content": record.output})
        return result

    def read_file(ctx: RunContext[None], path: str) -> str:
        """Read a UTF-8 file inside the workspace."""
        return observed(ctx.tool_call_id, read, path=path)

    def write_file(ctx: RunContext[None], path: str, content: str) -> dict:
        """Create or replace a UTF-8 file inside the workspace."""
        return observed(ctx.tool_call_id, write, path=path, content=content)

    def execute(ctx: RunContext[None], command: str) -> dict:
        """Run a command inside the experiment container and return its result."""
        return observed(ctx.tool_call_id, run, command=command)

    tools = {"read_file": read_file, "write_file": write_file, "execute": execute}
    for name in tool_names:
        agent.tool(tools[name])
    return await agent.run(prompt, usage_limits=UsageLimits(request_limit=max_requests, tool_calls_limit=max_tool_calls))
