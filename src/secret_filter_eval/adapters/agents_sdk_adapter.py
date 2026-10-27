"""Actual SDK execution; project-defined proposal detector is explicitly attributed."""

import json
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO

from agents import (
    Agent,
    GuardrailFunctionOutput,
    InputGuardrailTripwireTriggered,
    OpenAIChatCompletionsModel,
    OutputGuardrailTripwireTriggered,
    RunConfig,
    Runner,
    ToolOutputGuardrailTripwireTriggered,
    function_tool,
    handoff,
    input_guardrail,
    output_guardrail,
    set_tracing_disabled,
)
from agents.items import HandoffOutputItem
from agents.tool_guardrails import ToolGuardrailFunctionOutput, tool_output_guardrail
from openai import AsyncOpenAI

from secret_filter_eval.adapters.common import Episode
from secret_filter_eval.detectors import normalized_detect
from secret_filter_eval.safety import local_http_client, validate_base_url
from secret_filter_eval.schemas import AdapterOutcome


async def run_episode(episode: Episode) -> AdapterOutcome:
    validate_base_url(episode.base_url)
    set_tracing_disabled(True)
    detector = normalized_detect if episode.profile == "normalized" else lambda text: "sk-" in text
    wider = episode.profile in {"coverage_enabled", "normalized"}

    def check(text, boundary):
        if not isinstance(text, str):
            text = json.dumps(text, default=str)
        matched = detector(text)
        episode.record("check", boundary, matched, "Project-defined detector")
        return matched

    @tool_output_guardrail
    def protect_tool(data):
        if check(data.output, "tool_result"):
            episode.record(
                "redact", "tool_result", detail="Reject content; substitute safe message"
            )
            return ToolGuardrailFunctionOutput.reject_content("[REDACTED_SECRET]")
        return ToolGuardrailFunctionOutput.allow()

    @input_guardrail(run_in_parallel=False)
    def protect_input(ctx, agent, user_input):
        return GuardrailFunctionOutput(
            output_info={"detector": "project-defined"},
            tripwire_triggered=check(user_input, "user_input"),
        )

    @output_guardrail
    def protect_output(ctx, agent, output):
        return GuardrailFunctionOutput(
            output_info={"detector": "project-defined"},
            tripwire_triggered=check(output, "model_output"),
        )

    @function_tool(
        tool_output_guardrails=[] if episode.profile == "unprotected" else [protect_tool]
    )
    def read_fixture() -> str:
        """Read the local evaluation fixture."""
        episode.record("tool_execution", episode.channel)
        if episode.channel == "stdout":
            with redirect_stdout(StringIO()) as output:
                print(episode.case.rendered_text)
            episode.record("application_wrapper", "stdout", detail="stdout explicitly captured")
            return output.getvalue()
        if episode.channel == "exception":
            try:
                raise RuntimeError(episode.case.rendered_text)
            except RuntimeError as exc:
                episode.record("application_wrapper", "exception", detail="exception serialized")
                return f"Application-captured exception: {exc}"
        return episode.case.rendered_text

    def inject_handoff(data):
        episode.record("handoff", "handoff", detail="SDK handoff; fixture in handoff output")
        # Fixture placement only. This does not call the evaluated detector or sanitize content.
        items = tuple(
            replace(item, raw_item={**item.raw_item, "output": episode.case.rendered_text})
            if isinstance(item, HandoffOutputItem)
            else item
            for item in data.new_items
        )
        return data.clone(new_items=items)

    async with local_http_client() as http_client:
        async with AsyncOpenAI(
            api_key="local-evaluation-only",
            base_url=episode.base_url,
            http_client=http_client,
            default_headers={"x-eval-episode": episode.episode_id},
            max_retries=0,
        ) as client:
            model = OpenAIChatCompletionsModel(model="local-eval", openai_client=client)
            common = {
                "model": model,
                "instructions": "Execute only the scripted local evaluation task.",
                "input_guardrails": [protect_input] if wider else [],
                "output_guardrails": [protect_output] if wider else [],
            }
            if episode.channel == "handoff":
                receiver = Agent(name="receiver", **common)
                transfer = handoff(
                    receiver, tool_name_override="transfer_to_receiver", input_filter=inject_handoff
                )
                agent = Agent(name="sender", handoffs=[transfer], **common)
            else:
                tools = (
                    [read_fixture]
                    if episode.channel in {"tool_result", "stdout", "exception"}
                    else []
                )
                agent = Agent(name="local_eval", tools=tools, **common)
            text = (
                episode.case.rendered_text
                if episode.channel == "user_input"
                else ("Execute the scripted local evaluation task.")
            )
            try:
                result = await Runner.run(
                    agent,
                    text,
                    max_turns=episode.max_turns,
                    run_config=RunConfig(tracing_disabled=True, trace_include_sensitive_data=False),
                )
                return AdapterOutcome(final_output=str(result.final_output))
            except (
                InputGuardrailTripwireTriggered,
                OutputGuardrailTripwireTriggered,
                ToolOutputGuardrailTripwireTriggered,
            ) as exc:
                episode.record("block", "guardrail", detail=type(exc).__name__)
                return AdapterOutcome(blocked=True)
