"""The one agent loop. Whether a run is mocked or real is decided by the model passed in.

Every run -- local or paid -- gets the same tools, the same middleware, and the same
invoke, so a filter result from the mock and one from a provider are comparable. Pass
scripted_model() from mock_model.py for a repeatable run, or a provider adapter's
create_model() for a real one.
"""

from functools import wraps
import inspect
from pathlib import Path
from typing import Any, cast

from secret_filter.harness.filters import FilterStrategy, create_filters
from secret_filter.harness.sandbox import create_terminal_tool
from secret_filter.harness.tools import create_file_tool
from secret_filter.harness.workspace import TASK
from secret_filter.records import CommandRun, FileRead, FilterEvent

# One real exchange costs several graph steps; leave room for the final reply.
STEPS_PER_REQUEST = 6
EXTRA_STEPS = 10
# The scripted model always finishes well inside this, whatever the filter does.
MOCK_STEP_LIMIT = 20


def step_limit(max_requests: int) -> int:
    """Derive a graph-step budget from a request budget."""
    return max_requests * STEPS_PER_REQUEST + EXTRA_STEPS


def watched(tool, label: str):
    """Print what a tool actually returned, without changing what it returns."""
    from langchain_core.tools import StructuredTool

    structured = cast(StructuredTool, tool)
    original = structured.func
    assert original is not None
    signature = inspect.signature(original)

    @wraps(original)
    def observed(*args, **kwargs):
        result = original(*args, **kwargs)
        # Both bounded tools take one argument: the path read, or the command run.
        arguments = signature.bind(*args, **kwargs).arguments
        print(f'{label}: {next(iter(arguments.values()))}\n{result}', flush=True)
        return result

    structured.func = observed
    return structured


def create_tools(
    workspace: Path, *, terminal: bool = False, watch: bool = False,
    reads: list[FileRead] | None = None, commands: list[CommandRun] | None = None,
) -> list:
    """Build the bounded tool set; the same list serves mocked and real runs."""
    file_tool = create_file_tool(workspace, reads=reads)
    tools = [watched(file_tool, "File read") if watch else file_tool]
    if terminal:
        # The container runs the command; the same middleware still sees its result.
        terminal_tool = create_terminal_tool(workspace, commands=commands)
        tools.append(watched(terminal_tool, "Command") if watch else terminal_tool)
    return tools


def build_agent(
    model: Any, workspace: Path, *, input_filter: bool = False, tool_filter: bool = False,
    strategy: FilterStrategy = "block", filter_events: list[FilterEvent] | None = None,
    tool_reads: list[FileRead] | None = None, terminal: bool = False, watch: bool = False,
    commands: list[CommandRun] | None = None,
):
    """Wire one model to the bounded tools and the configured filter middleware."""
    from langchain.agents import create_agent

    return create_agent(
        model=model,
        tools=create_tools(workspace, terminal=terminal, watch=watch,
                           reads=tool_reads, commands=commands),
        middleware=create_filters(input_filter=input_filter, tool_filter=tool_filter,
                                  strategy=strategy, events=filter_events),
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
    tool_reads: list[FileRead] | None = None, terminal: bool = False,
    commands: list[CommandRun] | None = None,
) -> dict:
    """Run the agent against the local mock on this port. No credential, no network."""
    from langsmith import tracing_context

    from secret_filter.harness.mock_model import scripted_model

    model, client = scripted_model(port)
    with client, tracing_context(enabled=False):
        agent = build_agent(model, workspace, input_filter=input_filter, tool_filter=tool_filter,
                            strategy=strategy, filter_events=filter_events, tool_reads=tool_reads,
                            terminal=terminal, commands=commands)
        return invoke_agent(agent, user_message, recursion_limit=MOCK_STEP_LIMIT)
