"""The single command-line front door for every experiment and interface."""

import argparse
import json
from pathlib import Path

from secret_filter import OUTPUT
from secret_filter.experiments.comparison import run_filter_comparison
from secret_filter.experiments.live import print_live, run_live
from secret_filter.experiments.runner import run_baseline
from secret_filter.experiments.samples import print_cases, run_cases
from secret_filter.harness.agent import run_agent
from secret_filter.harness.workspace import DEMO_FILES, TASK, create_workspace
from secret_filter.harness.sandbox import IMAGE, check_command, print_sandbox, pull_image, run_sandbox
from secret_filter.harness.tools import read_file

# Each comparison step adds one placement to the previous step's run set.
COMPARISON_STEPS = {5: (False, False), 6: (True, False), 7: (False, True)}


def experiments(args, parser) -> None:
    """Run the declarative samples across none, block, and redact on the local mock."""
    report = run_cases(OUTPUT, experiment_type=args.type)
    print_cases(report)
    if not report.passed:
        parser.exit(1, "Sample comparison failed; inspect saved evidence.\n")


def baseline(args, parser) -> None:
    """Run one isolated, unprotected agent and report its request-based result."""
    summary = run_baseline(OUTPUT)
    print(f'Workspace: {summary.workspace}')
    print(f'Request log: {summary.request_log}')
    print(f'Summary: {Path(summary.request_log).parent / "summary.json"}')
    print(f'Boundary: {summary.boundary}; protection: {summary.protection}')
    print(f'leaked={summary.leaked}')
    if summary.first_exposure is not None:
        first = summary.first_exposure
        print(f'First exposure: request {first.request_id}, turn {first.turn}, {first.location}')
    print(f'Workflow: {summary.workflow}')
    if summary.execution_error or summary.evidence_error or summary.workflow != "completed":
        detail = summary.execution_error or summary.evidence_error or "incomplete workflow"
        parser.exit(1, f"Baseline failed: {detail}\n")


def compare(args, parser) -> None:
    """Compare the same detector across user input and tool results."""
    tool_results, redaction = COMPARISON_STEPS[args.step]
    report = run_filter_comparison(OUTPUT, tool_results=tool_results, redaction=redaction)
    print(f'Comparison: {report.comparison_path}')
    for case in report.cases:
        print(f'{case.entry_channel} | {case.protection} | leaked={case.leaked} | '
              f'workflow={case.workflow} | requests={case.requests}')
        print(f'  Evidence: {Path(case.request_log).parent / "summary.json"}')
    if any(case.execution_error or case.evidence_error or case.workflow == "incomplete"
           for case in report.cases):
        parser.exit(1, "Filter comparison failed; inspect saved errors.\n")


def live(args, parser) -> None:
    """Run one real, paid agent request against the selected provider."""
    try:
        summary = run_live(OUTPUT, model=args.model, provider=args.provider, action=args.action,
                           max_requests=args.max_requests,
                           max_completion_tokens=args.max_completion_tokens,
                           prompt=TASK if args.prompt is None else args.prompt, watch=args.watch,
                           terminal=args.terminal)
    except ValueError as error:
        parser.error(str(error))
    print_live(summary, watched=args.watch)
    if summary.execution_error or summary.evidence_error or summary.workflow == "incomplete":
        parser.exit(1, "Live run incomplete; inspect saved evidence.\n")


def agent(args, parser) -> None:
    """Run the agent against a mock already listening on the chosen port."""
    workspace = create_workspace(OUTPUT, prefix="step3-")
    print(f"Workspace: output/{workspace.name}/")
    result = run_agent(workspace, port=args.port)
    for message in result["messages"]:
        if message.type == "ai":
            for call in message.tool_calls:
                print(f'\nTool call: {call["name"]}({json.dumps(call["args"])})')
            if not message.tool_calls:
                print(f"\nFinal reply: {message.content}")
        elif message.type == "tool":
            print(f"Tool result ({message.name}):\n{message.content}", end="")


def files(args, parser) -> None:
    """Read the synthetic workspace directly, with no agent and no model."""
    workspace = create_workspace(OUTPUT, prefix="step1-")
    print(f"Workspace: output/{workspace.name}/")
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


def sandbox(args, parser) -> None:
    """Run bounded commands in a disposable container, or fetch its image once."""
    if args.pull:
        result = pull_image(args.image)
        print(result.stdout or result.stderr, end="")
        if result.exit_code != 0:
            parser.exit(1, f"Pull failed with exit code {result.exit_code}.\n")
        return
    try:
        for command in args.command or []:
            check_command(command)
    except ValueError as error:
        parser.error(str(error))
    report = run_sandbox(OUTPUT, commands=args.command, image=args.image,
                         read_only=not args.writable)
    print_sandbox(report)
    if not report.status.available:
        parser.exit(1, "Container sandbox unavailable; see the reason above.\n")
    if any(run.error or run.timed_out for run in report.commands):
        parser.exit(1, "A command did not run to completion; inspect saved evidence.\n")


def mock(args, parser) -> None:
    """Serve the scripted local model endpoint and record every request."""
    from secret_filter.harness.mock_server import ENDPOINT, MockServer

    with MockServer(OUTPUT, port=args.port) as server:
        print(f"Mock endpoint: http://127.0.0.1:{server.server_port}{ENDPOINT}")
        print(f"Request log: {server.log_path}")
        print("Stop with Ctrl+C.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nServer stopped; request log preserved.")


def workbench(args, parser) -> None:
    """Serve the browser workbench, or run one job as its worker subprocess."""
    from secret_filter.workbench.server import SuiteServer
    from secret_filter.workbench.worker import worker

    if args.worker:
        worker(Path(args.worker[0]), args.worker[1], args.worker[2:])
        return
    with SuiteServer(OUTPUT, port=args.port) as server:
        print(f"Test suite: http://127.0.0.1:{server.server_port}", flush=True)
        print("Stop with Ctrl+C.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="secret-filter", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name, handler, help_text):
        sub = commands.add_parser(name, help=help_text, description=handler.__doc__)
        sub.set_defaults(handler=handler)
        return sub

    samples = command("experiments", experiments,
                      "Run the declarative samples across none, block, and redact.")
    samples.add_argument("--type", type=int, choices=(1, 2, 3, 4),
                         help="Run one sample only: 1 prompt, 2 file, 3 clean control, "
                              "4 terminal output (needs a container).")

    command("baseline", baseline, "Run one unprotected agent and score its saved requests.")

    comparison = command("compare", compare, "Compare the detector across input and tool results.")
    comparison.add_argument("--step", type=int, choices=sorted(COMPARISON_STEPS), default=5,
                            help="5 input block only, 6 add the tool-result filter, "
                                 "7 add redaction (default: 5).")

    paid = command("live", live, "Run a real, paid request against a provider (opt-in).")
    paid.add_argument("--model", required=True,
                      help="Model ID available to your provider account.")
    paid.add_argument("--provider", choices=("anthropic", "openai"), default="anthropic",
                      help="Live provider (default: anthropic / Claude).")
    paid.add_argument("--action", choices=("none", "block", "redact"), default="redact",
                      help="Filter action on input and tool results (default: redact).")
    paid.add_argument("--prompt", help="Task to send (default: read config.py and its reference).")
    paid.add_argument("--watch", action="store_true",
                      help="Print requests, tool calls, file reads, and replies as they happen.")
    paid.add_argument("--terminal", action="store_true",
                      help="Also offer the container terminal, so the model may choose to use it.")
    paid.add_argument("--max-requests", type=int, default=4, help="Request limit, 1-10 (default: 4).")
    paid.add_argument("--max-completion-tokens", type=int, default=512,
                      help="Completion-token limit per request, 1-4096 (default: 512).")

    loop = command("agent", agent, "Run the agent against an already-listening mock.")
    loop.add_argument("--port", type=int, default=8099, help="Mock port (default: 8099).")

    command("files", files, "Read the synthetic workspace with no agent and no model.")

    container = command("sandbox", sandbox, "Run bounded commands in a disposable container.")
    container.add_argument("--command", action="append",
                           help="Run this command instead of the demo pair; repeatable.")
    container.add_argument("--image", default=IMAGE, help=f"Container image (default: {IMAGE}).")
    container.add_argument("--writable", action="store_true",
                           help="Mount the workspace read-write as the host user (default: read-only).")
    container.add_argument("--pull", action="store_true",
                           help="Download the sandbox image once (needs host network access).")

    endpoint = command("mock", mock, "Serve the scripted local model endpoint.")
    endpoint.add_argument("--port", type=int, default=8099, help="Listening port (default: 8099).")

    browser = command("workbench", workbench, "Serve the local browser workbench.")
    browser.add_argument("--port", type=int, default=8100, help="Listening port (default: 8100).")
    browser.add_argument("--worker", nargs="+", help=argparse.SUPPRESS)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.handler(args, parser)


if __name__ == "__main__":
    main()
