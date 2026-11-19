"""The one agent loop. Whether a run is mocked or real is decided by the model passed in.

Every run -- local or paid -- gets the same tools, the same middleware, and the same
invoke, so a filter result from the mock and one from a provider are comparable. Pass
scripted_model() from mock_model.py for a repeatable run, or a provider adapter's
create_model() for a real one.
"""

import json
from pathlib import Path
from typing import Any

from secret_filter.harness.filters import FilterStrategy, create_filters
from secret_filter.harness.toolkits import DEFAULT_TOOLKIT, build_tools, get_toolkit
from secret_filter.harness.workspace import TASK
from secret_filter.records import FilterEvent, ToolInvocation

# One real exchange costs several graph steps; leave room for the final reply.
STEPS_PER_REQUEST = 6
EXTRA_STEPS = 10
# The scripted model always finishes well inside this, whatever the filter does.
MOCK_STEP_LIMIT = 20


def step_limit(max_requests: int) -> int:
    """Derive a graph-step budget from a request budget."""
    return max_requests * STEPS_PER_REQUEST + EXTRA_STEPS


def observe_tools(calls: list[ToolInvocation] | None, *, watch: bool = False,
                  trace: Path | None = None):
    """Capture actual calls by ID and raw results before any next-request filtering."""
    from langchain.agents.middleware import wrap_tool_call

    def append(event, payload):
        if trace is not None:
            if hasattr(payload, "model_dump"):
                payload = payload.model_dump(mode="json")
            with trace.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"event": event, "payload": payload}, default=str) + "\n")

    @wrap_tool_call
    def observe_tool_call(request, handler):
        call = request.tool_call
        record = ToolInvocation(call_id=call["id"], tool=call["name"],
                                arguments=dict(call["args"]))
        if calls is not None:
            calls.append(record)
        if watch:
            print(f'Tool call: {record.tool}({json.dumps(record.arguments)})', flush=True)
        append("tool_start", record.arguments or str(record.arguments))
        try:
            try:
                message = handler(request)
            except ValueError as error:
                # Invalid input (e.g. a multi-line command): tell the model, as argument
                # validation errors already do, instead of ending the run.
                from langchain_core.messages import ToolMessage

                message = ToolMessage(content=f"Error: {error} Please fix the call and try again.",
                                      tool_call_id=call["id"], name=call["name"], status="error")
            append("tool_end", message)
            if not isinstance(message.content, str):
                raise TypeError("Workspace tools must return text tool messages.")
            record.output = message.content
            if message.status == "error":
                record.error = message.content
            if watch:
                print(f'Tool result ({record.tool}):\n{record.output}', flush=True)
            return message
        except Exception as error:
            record.error = f"{type(error).__name__}: {error}"
            append("tool_error", str(error))
            raise

    return observe_tool_call


def create_tools(workspace: Path, *, toolkit: str = DEFAULT_TOOLKIT) -> list:
    """Build exactly what the shared toolkit declares."""
    return build_tools(get_toolkit(toolkit), workspace)


def build_agent(
    model: Any, workspace: Path, *, input_filter: bool = False, tool_filter: bool = False,
    strategy: FilterStrategy = "block", filter_events: list[FilterEvent] | None = None,
    toolkit: str = DEFAULT_TOOLKIT,
    watch: bool = False,
    tool_calls: list[ToolInvocation] | None = None,
    extra_middleware: list | None = None,
    trace: Path | None = None,
):
    """Wire one model to the bounded tools and the configured filter middleware."""
    from langchain.agents import create_agent

    return create_agent(
        model=model,
        tools=create_tools(workspace, toolkit=toolkit),
        middleware=[observe_tools(tool_calls, watch=watch, trace=trace),
                    *(extra_middleware or []),
                    *create_filters(input_filter=input_filter, tool_filter=tool_filter,
                                    strategy=strategy, events=filter_events)],
    )


def invoke_agent(agent, user_message: str, *, recursion_limit: int) -> dict:
    """Run one conversation under an explicit graph-step budget."""
    return agent.invoke(
        {"messages": [{"role": "user", "content": user_message}]},
        config={"recursion_limit": recursion_limit},
    )


def run_agent(
    workspace: Path, port: int = 8099, *, user_message: str = TASK, input_filter: bool = False,
    tool_filter: bool = False, strategy: FilterStrategy = "block",
    filter_events: list[FilterEvent] | None = None,
    toolkit: str = DEFAULT_TOOLKIT,
    tool_calls: list[ToolInvocation] | None = None,
) -> dict:
    """Run the agent against the local mock on this port. No credential, no network."""
    from langsmith import tracing_context

    from secret_filter.harness.mock_model import scripted_model

    model, client = scripted_model(port)
    with client, tracing_context(enabled=False):
        agent = build_agent(model, workspace, input_filter=input_filter, tool_filter=tool_filter,
                            strategy=strategy, filter_events=filter_events,
                            toolkit=toolkit, tool_calls=tool_calls)
        return invoke_agent(agent, user_message, recursion_limit=MOCK_STEP_LIMIT)
