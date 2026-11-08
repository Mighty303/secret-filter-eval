"""The single command-line front door for every experiment and interface."""

import argparse
import json
from pathlib import Path

from secret_filter import OUTPUT
from secret_filter.harness.agent import DEMO_FILES, TASK, create_workspace, run_agent
from secret_filter.harness.tools import read_file
from secret_filter.experiments.comparison import run_filter_comparison
from secret_filter.experiments.live import print_live, run_live
from secret_filter.experiments.runner import run_baseline
from secret_filter.experiments.samples import print_cases, run_cases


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
    if args.experiment_type is not None and not args.cases:
        parser.error("--experiment-type requires --cases.")
    if not args.live and (args.watch or any(value is not None for value in (
        args.provider, args.model, args.prompt, args.action, args.max_requests, args.max_completion_tokens,
    ))):
        parser.error("--provider, --model, --prompt, --watch, --action, and model limits require --live.")
    if args.cases:
        report = run_cases(OUTPUT, experiment_type=args.experiment_type)
        print_cases(report)
        if not report.passed:
            parser.exit(1, "Sample comparison failed; inspect saved evidence.\n")
        return
    if args.live:
        if not args.model:
            parser.error("--live requires --model with an ID available to your provider account.")
        try:
            summary = run_live(OUTPUT, model=args.model, provider=args.provider or "anthropic",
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
        report = run_filter_comparison(OUTPUT, tool_results=args.tool_filter, redaction=args.redact)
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
        summary = run_baseline(OUTPUT)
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

    workspace = create_workspace(OUTPUT, prefix="step3-" if args.agent else "step1-")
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
