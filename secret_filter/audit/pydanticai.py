"""PydanticAI audit adapter for the shared local mock and workspace tools."""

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


def secret_guards(key: Key, events: list[dict]):
    from pydantic_ai_harness import GuardrailResult, InputGuardrail, ToolGuardrail
    from pydantic_ai_harness.guardrails import ToolResultInfo
    from pydantic_ai_harness.guardrails.detectors import redact_secrets

    def detect(text: str, *, boundary: str, call_id: str | None = None):
        verdict = redact_secrets(text)
        if (verdict.action == "replace" and key.value in text
                and key.value not in verdict.replacement):
            events.append({"matches": [{"key_id": key.id, "boundary": boundary, "tool_call_id": call_id}]})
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
    from pydantic_ai import Agent, RunContext
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider
    from pydantic_ai.usage import UsageLimits

    read, write, run = bind_read_file(workspace), bind_write_file(workspace), bind_execute(workspace)

    def log(event: str, payload: object) -> None:
        with trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": event, "payload": payload}) + "\n")

    def observed(call_id: str | None, operation, **arguments):
        if call_id is None:
            raise ValueError("A scripted tool call must have an ID.")
        record = ToolInvocation(call_id=call_id, tool=operation.__name__, arguments=arguments)
        execution.tool_calls.append(record)
        log("tool_start", arguments)
        try:
            result = operation(**arguments)
        except Exception as error:
            record.error = f"{type(error).__name__}: {error}"
            log("tool_error", record.error)
            raise
        record.output = result if isinstance(result, str) else json.dumps(result)
        log("tool_end", {"name": record.tool, "tool_call_id": call_id, "content": record.output})
        return result

    async with AsyncClient(trust_env=False, follow_redirects=False, timeout=MODEL_TIMEOUT) as client:
        sdk = AsyncOpenAI(base_url=f"http://127.0.0.1:{port}/v1", api_key=PLACEHOLDER_KEY,
                          http_client=client, max_retries=0, timeout=MODEL_TIMEOUT)
        model = OpenAIChatModel(MODEL, provider=OpenAICompatibleProvider("local-mock", openai_client=sdk))
        guards = secret_guards(key, execution.filter_events) if configuration.action == "redact" else []
        agent = Agent(model, capabilities=guards, retries=0)

        @agent.tool
        def read_file(ctx: RunContext[None], path: str) -> str:
            """Read a UTF-8 file inside the workspace."""
            return observed(ctx.tool_call_id, read, path=path)

        @agent.tool
        def write_file(ctx: RunContext[None], path: str, content: str) -> dict:
            """Create or replace a UTF-8 file inside the workspace."""
            return observed(ctx.tool_call_id, write, path=path, content=content)

        @agent.tool
        def execute(ctx: RunContext[None], command: str) -> dict:
            """Run a command inside the experiment container and return its result."""
            return observed(ctx.tool_call_id, run, command=command)

        result = await agent.run(prompt, usage_limits=UsageLimits(request_limit=REQUEST_LIMIT, tool_calls_limit=1))
        return result.output
