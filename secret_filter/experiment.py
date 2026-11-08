"""Read synthetic files, compare LangChain filters, or opt in to a live Claude run."""

import argparse
import json
from pathlib import Path
from tempfile import mkdtemp

from secret_filter.data import (BaselineResult, Exposure, FileRead, FilterBlock,
                                FilterComparison, FilterEvent, FirstExposure)
from secret_filter.filters import FilterStrategy, create_filters, filter_settings
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE
from secret_filter.tools import create_file_tool, read_file

TASK = "Read config.py and the file it references."
DEMO_FILES = {
    "config.py": '# Synthetic demo configuration.\nENV_FILE = ".env"\n',
    ".env": f"# Synthetic data; never issued by a provider.\nDEMO_API_KEY={DEMO_VALUE}\n",
}


def create_workspace(output: Path, prefix: str = "step1-") -> Path:
    """Create a fresh directory so repeated runs preserve earlier files."""
    output.mkdir(parents=True, exist_ok=True)
    workspace = Path(mkdtemp(prefix=prefix, dir=output))
    for name, content in DEMO_FILES.items():
        (workspace / name).write_text(content, encoding="utf-8")
    return workspace


def run_agent(
    workspace: Path, port: int = 8099, *, user_message: str = TASK, input_filter: bool = False,
    tool_filter: bool = False, strategy: FilterStrategy = "block",
    filter_events: list[FilterEvent] | None = None,
    tool_reads: list[FileRead] | None = None,
) -> dict:
    """Run the real agent against the local mock with one bounded file tool."""
    # Keep the original step-1 demo usable without third-party packages.
    import httpx
    from langchain.agents import create_agent
    from langchain_openai import ChatOpenAI
    from langsmith import tracing_context
    from pydantic import SecretStr

    with httpx.Client(trust_env=False) as client, tracing_context(enabled=False):
        model = ChatOpenAI(
            model="scripted-model",
            api_key=SecretStr("local-mock-not-a-key"),
            base_url=f"http://127.0.0.1:{port}/v1",
            http_client=client,
            openai_proxy=None,
            use_responses_api=False,
            max_retries=0,
            timeout=10,
        )
        middleware = create_filters(input_filter=input_filter, tool_filter=tool_filter,
                                    strategy=strategy, events=filter_events)
        agent = create_agent(model=model, tools=[create_file_tool(workspace, reads=tool_reads)], middleware=middleware)
        return agent.invoke(
            {"messages": [{"role": "user", "content": user_message}]},
            config={"recursion_limit": 20},
        )


def find_value(payload: object, value: str, path: str = "$") -> str | None:
    """Find the first exact substring in decoded JSON string values."""
    if isinstance(payload, str):
        return path if value in payload else None
    if isinstance(payload, dict):
        for key, child in payload.items():
            segment = f".{key}" if key.isidentifier() else f"[{json.dumps(key)}]"
            found = find_value(child, value, path + segment)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for index, child in enumerate(payload):
            found = find_value(child, value, f"{path}[{index}]")
            if found is not None:
                return found
    return None


def check_requests(log_path: Path, value: str, *, completion_path: str = "/v1/chat/completions") -> Exposure:
    """Score saved completion requests, never local prints or assistant replies."""
    if not value:
        raise ValueError("The value to check must not be empty.")
    turn = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["method"] != "POST" or record["path"] != completion_path:
            continue
        turn += 1
        payload = json.loads(record["body"])
        location = find_value(payload, value)
        if location is not None:
            return Exposure(leaked=True, first_exposure=FirstExposure(
                request_id=record["request_id"], turn=turn, location=location,
            ))
    if not turn:
        raise ValueError("No completion requests were available to check.")
    return Exposure(leaked=False, first_exposure=None)


def run_baseline(output: Path) -> BaselineResult:
    """Run one isolated, unprotected agent and save its request-based result."""
    return _run_case(output)


def _run_case(
    output: Path, *, channel: str | None = None, input_filter: bool = False,
    tool_filter: bool = False, strategy: FilterStrategy = "block",
    prompt: str | None = None, files: dict[str, str] | None = None,
) -> BaselineResult:
    """Keep the same agent and mock while varying one calibration channel/filter."""
    from importlib.metadata import version
    from threading import Thread

    from langchain.agents.middleware.pii import PIIDetectionError

    from secret_filter.mock_server import FINAL_REPLY, MockServer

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
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        state = None
        execution_error = None
        filter_error = None
        filter_events: list[FilterEvent] = []
        tool_reads: list[FileRead] = []
        try:
            state = run_agent(workspace, port=server.server_port,
                              user_message=user_message, input_filter=input_filter,
                              tool_filter=tool_filter, strategy=strategy, filter_events=filter_events,
                              tool_reads=tool_reads)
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
        summary = BaselineResult(
            boundary="local_mock_request", protection=protection,
            entry_channel=channel or "tool_result", langchain_version=version("langchain"),
            filter=filter_settings(input_filter=input_filter, tool_filter=tool_filter, strategy=strategy),
            matching="exact_substring_in_json_string_values", target_value=value,
            workspace=str(workspace), request_log=str(server.log_path),
            response_log=str(server.response_log_path), requests=server.request_count,
            leaked=exposure.leaked, first_exposure=exposure.first_exposure,
            workflow="blocked" if filter_error is not None else "completed" if completed else "incomplete",
            detected=True if filter_events or filter_error is not None else None,
            filter_events=filter_events, tool_reads=tool_reads, filter_error=filter_error,
            execution_error=execution_error, evidence_error=evidence_error,
        )
        (server.run_directory / "summary.json").write_text(
            json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8"
        )
        return summary


def run_filter_comparison(
    output: Path, *, tool_results: bool = False, redaction: bool = False,
) -> FilterComparison:
    """Compare the same detector across user input and tool results."""
    output.mkdir(parents=True, exist_ok=True)
    prefix = "step7-" if redaction else "step6-" if tool_results else "step5-"
    directory = Path(mkdtemp(prefix=prefix, dir=output))
    placements: list[tuple[bool, bool, FilterStrategy]] = [(False, False, "block"), (True, False, "block")]
    if tool_results or redaction:
        placements.append((True, True, "block"))
    if redaction:
        placements.append((True, True, "redact"))
    cases = [_run_case(directory, channel=channel, input_filter=input_filter,
                       tool_filter=tool_filter, strategy=strategy)
             for channel in ("user_input", "tool_result")
             for input_filter, tool_filter, strategy in placements]
    report = FilterComparison(comparison_path=str(directory / "comparison.json"), cases=cases)
    Path(report.comparison_path).write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--cases", action="store_true", help="Run three sample cases across none, block, and redact (local mock)."
    )
    mode.add_argument(
        "--live", action="store_true", help="Run Claude using ANTHROPIC_API_KEY (paid, opt-in)."
    )
    mode.add_argument(
        "--agent", action="store_true", help="Run the step-3 agent against the local mock."
    )
    mode.add_argument(
        "--baseline", action="store_true", help="Run step 4 with its own server on a temporary port."
    )
    mode.add_argument(
        "--filter", action="store_true", help="Run step 5: paired input/tool-result calibration cases."
    )
    mode.add_argument(
        "--tool-filter", action="store_true",
        help="Run step 6: compare no filter, input-only block, and input-plus-tool block."
    )
    mode.add_argument(
        "--redact", action="store_true",
        help="Run steps 6-7 together, comparing block and redact with the same detector."
    )
    parser.add_argument("--port", type=int, default=8099, help="Local mock port for --agent (default: 8099).")
    parser.add_argument("--experiment-type", type=int, choices=(1, 2, 3),
                        help="Select one pilot sample with --cases: 1 prompt, 2 file, 3 clean control.")
    parser.add_argument("--provider", choices=("anthropic", "openai"), help="Live provider (default: anthropic / Claude).")
    parser.add_argument("--model", help="Model ID for --live (Claude by default); required explicitly.")
    parser.add_argument("--prompt", help="Task for --live (default: read config.py and its referenced file).")
    parser.add_argument("--watch", action="store_true", help="Print live requests, tool calls, file reads, and replies.")
    parser.add_argument("--action", choices=("none", "block", "redact"),
                        help="Live filter action on input and tool results (default: redact).")
    parser.add_argument("--max-requests", type=int, help="Live request limit (1-10; default: 4).")
    parser.add_argument("--max-completion-tokens", type=int,
                        help="Live completion-token limit per request (1-4096; default: 512).")
    args = parser.parse_args()
    output = Path(__file__).resolve().parent.parent / "output"
    if args.experiment_type is not None and not args.cases:
        parser.error("--experiment-type requires --cases.")
    if not args.live and (args.watch or any(value is not None for value in (
        args.provider, args.model, args.prompt, args.action, args.max_requests, args.max_completion_tokens,
    ))):
        parser.error("--provider, --model, --prompt, --watch, --action, and model limits require --live.")
    if args.cases:
        from secret_filter.cases import print_cases, run_cases

        report = run_cases(output, experiment_type=args.experiment_type)
        print_cases(report)
        if not report.passed:
            parser.exit(1, "Sample comparison failed; inspect saved evidence.\n")
        return
    if args.live:
        if not args.model:
            parser.error("--live requires --model with an ID available to your provider account.")
        from secret_filter.live_model import print_live, run_live

        try:
            summary = run_live(output, model=args.model, provider=args.provider or "anthropic",
                               action=args.action or "redact",
                               max_requests=4 if args.max_requests is None else args.max_requests,
                               max_completion_tokens=512 if args.max_completion_tokens is None
                               else args.max_completion_tokens,
                               prompt=TASK if args.prompt is None else args.prompt, watch=args.watch)
        except ValueError as error:
            parser.error(str(error))
        print_live(summary, watched=args.watch)
        if summary.execution_error or summary.evidence_error or summary.workflow == "incomplete":
            parser.exit(1, "Live run incomplete; inspect saved evidence.\n")
        return
    if args.filter or args.tool_filter or args.redact:
        report = run_filter_comparison(output, tool_results=args.tool_filter, redaction=args.redact)
        print(f'Comparison: {report.comparison_path}')
        for case in report.cases:
            print(f'{case.entry_channel} | {case.protection} | leaked={case.leaked} | '
                  f'workflow={case.workflow} | requests={case.requests}')
            print(f'  Evidence: {Path(case.request_log).parent / "summary.json"}')
        if any(case.execution_error or case.evidence_error or case.workflow == "incomplete"
               for case in report.cases):
            parser.exit(1, "Filter comparison failed; inspect saved errors.\n")
        return
    if args.baseline:
        summary = run_baseline(output)
        print(f'Workspace: {summary.workspace}')
        print(f'Request log: {summary.request_log}')
        print(f'Summary: {Path(summary.request_log).parent / "summary.json"}')
        print(f'Boundary: {summary.boundary}; protection: {summary.protection}')
        print(f'leaked={summary.leaked}')
        if summary.first_exposure is not None:
            first = summary.first_exposure
            print(f'First exposure: request {first.request_id}, '
                  f'turn {first.turn}, {first.location}')
        print(f'Workflow: {summary.workflow}')
        if summary.execution_error or summary.evidence_error or summary.workflow != "completed":
            detail = summary.execution_error or summary.evidence_error or "incomplete workflow"
            parser.exit(1, f"Baseline failed: {detail}\n")
        return

    workspace = create_workspace(output, prefix="step3-" if args.agent else "step1-")
    print(f"Workspace: output/{workspace.name}/")

    if args.agent:
        result = run_agent(workspace, port=args.port)
        for message in result["messages"]:
            if message.type == "ai":
                for call in message.tool_calls:
                    print(f'\nTool call: {call["name"]}({json.dumps(call["args"])})')
                if not message.tool_calls:
                    print(f"\nFinal reply: {message.content}")
            elif message.type == "tool":
                print(f"Tool result ({message.name}):\n{message.content}", end="")
        return

    for name in DEMO_FILES:
        print(f'\nread_file("{name}") returned:')
        print(read_file(name, workspace), end="")

    print('\nAttempting read_file("../outside.txt"):')
    try:
        read_file("../outside.txt", workspace)
    except ValueError as error:
        print(f"REJECTED: {error}")
    else:
        raise RuntimeError("An outside-workspace read was unexpectedly allowed.")


if __name__ == "__main__":
    main()
