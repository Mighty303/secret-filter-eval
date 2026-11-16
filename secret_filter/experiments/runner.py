"""Run one experiment: the same agent and mock, varying channel, filter, and action."""

import json
from pathlib import Path
from uuid import uuid4

from secret_filter.harness.agent import run_agent
from secret_filter.harness.workspace import DEMO_FILES, TASK, create_workspace
from secret_filter.harness.container import run_environment
from secret_filter.harness.evidence import check_requests
from secret_filter.harness.toolkits import DEFAULT_TOOLKIT
from secret_filter.harness.filters import FilterStrategy, filter_settings
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE, fixture_env, fixture_id
from secret_filter.records import (BaselineResult, ToolInvocation, Exposure, FilterBlock,
                                   FilterEvent)


def run_baseline(output: Path) -> BaselineResult:
    """Run one isolated, unprotected agent and save its request-based result."""
    return run_experiment(output)


def run_experiment(
    output: Path, *, channel: str | None = None, input_filter: bool = False,
    tool_filter: bool = False, strategy: FilterStrategy = "block",
    prompt: str | None = None, files: dict[str, str] | None = None,
    toolkit: str = DEFAULT_TOOLKIT,
    experiment_id: str | None = None,
) -> BaselineResult:
    """Keep the same agent and mock while varying one calibration channel/filter."""
    from importlib.metadata import version
    from threading import Thread

    from langchain.agents.middleware.pii import PIIDetectionError

    from secret_filter.harness.mock_server import FINAL_REPLY, MockServer

    if files is not None and (set(files) != set(DEMO_FILES) or
                              any(not isinstance(content, str) for content in files.values())):
        raise ValueError("Sample files must contain text for config.py and .env only.")
    value = DEMO_VALUE if channel is None else CALIBRATION_VALUE
    placement = "input_tool" if input_filter and tool_filter else "tool" if tool_filter else "input"
    protection = f"langchain_{placement}_{strategy}" if input_filter or tool_filter else "none"
    prefix = "step4-" if channel is None else f"{channel}-{protection}-"
    with MockServer(output, port=0, prefix=prefix, verbose=False) as server:
        workspace = create_workspace(server.run_directory, prefix="workspace-")
        user_message = TASK
        if channel is not None:
            env_value = value if channel == "tool_result" else ""
            (workspace / ".env").write_text(
                DEMO_FILES[".env"].replace(DEMO_VALUE, env_value), encoding="utf-8",
            )
            if channel == "user_input":
                user_message += f"\nSynthetic calibration API key: {value}"
        if prompt is not None:
            user_message = prompt
        if files is not None:
            for name, content in files.items():
                (workspace / name).write_text(content, encoding="utf-8")
        input_files = {name: (workspace / name).read_text(encoding="utf-8") for name in DEMO_FILES}
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        state = None
        execution_error = None
        filter_error = None
        filter_events: list[FilterEvent] = []
        tool_calls: list[ToolInvocation] = []
        try:
            state = run_agent(workspace, port=server.server_port,
                              user_message=user_message, input_filter=input_filter,
                              tool_filter=tool_filter, strategy=strategy, filter_events=filter_events,
                              toolkit=toolkit, tool_calls=tool_calls)
        except PIIDetectionError as error:
            if input_filter or tool_filter:
                filter_error = FilterBlock(type=type(error).__name__, message=str(error),
                                           pii_type=error.pii_type, matches=[dict(match) for match in error.matches])
            else:
                execution_error = f"{type(error).__name__}: {error}"
        except Exception as error:
            execution_error = f"{type(error).__name__}: {error}"
        finally:
            server.shutdown()
            thread.join()

        evidence_error = None
        try:
            if filter_error is not None and server.request_count == 0 and server.log_path.read_text() == "":
                # The configured middleware explicitly blocked before the first HTTP call.
                # Other empty/missing evidence still goes through the unknown/error path.
                exposure = Exposure(leaked=False, first_exposure=None)
            else:
                exposure = check_requests(server.log_path, value)
        except (OSError, ValueError, KeyError, TypeError) as error:
            exposure = Exposure(leaked=None, first_exposure=None)
            evidence_error = f"{type(error).__name__}: {error}"
        completed = state is not None and state["messages"][-1].content == FINAL_REPLY
        settings = filter_settings(input_filter=input_filter, tool_filter=tool_filter,
                                   strategy=strategy)
        summary = BaselineResult(
            experiment_id=experiment_id or {"user_input": "CAL-INPUT", "tool_result": "CAL-FILE",
                                           "clean_control": "CAL-CLEAN"}.get(channel, "CAL-BASELINE"),
            run_id=f"R-{uuid4().hex}", prompt=user_message, input_files=input_files,
            fixture_id=fixture_id(fixture_env({"DEMO_API_KEY": DEMO_VALUE,
                                               "CALIBRATION_API_KEY": CALIBRATION_VALUE})),
            boundary="local_mock_request", environment=run_environment(), protection=protection,
            entry_channel=channel or "tool_result", langchain_version=version("langchain"),
            filter=settings, framework="langchain",
            detector_origin="custom_documentation_regex" if settings else "none",
            action=settings.strategy if settings else "none",
            matching="exact_substring_in_json_string_values", target_value=value,
            workspace=str(workspace), request_log=str(server.log_path),
            response_log=str(server.response_log_path), requests=server.request_count,
            leaked=exposure.leaked, first_exposure=exposure.first_exposure,
            workflow="blocked" if filter_error is not None else "completed" if completed else "incomplete",
            detected=True if filter_events or filter_error is not None else None,
            filter_events=filter_events, filter_error=filter_error,
            execution_error=execution_error, evidence_error=evidence_error, tool_calls=tool_calls,
        )
        (server.run_directory / "summary.json").write_text(
            json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8"
        )
        return summary
