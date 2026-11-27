"""The single command-line front door for every experiment and interface."""

import argparse
import json
import os
from pathlib import Path
import sys

from secret_filter import OUTPUT
from secret_filter.fixtures import FIXTURE_FILE_ENV
from secret_filter.harness.container import inside_container, run_in_container
from secret_filter.providers import get_provider
from secret_filter.experiments.comparison import run_filter_comparison
from secret_filter.experiments.benchmark import run_benchmark
from secret_filter.experiments.live import print_live, run_live
from secret_filter.experiments.runner import run_baseline
from secret_filter.experiments.results import write_results
from secret_filter.experiments.samples import print_cases, run_cases
from secret_filter.harness.agent import run_agent
from secret_filter.harness.workspace import TASK, create_workspace
from secret_filter.harness.sandbox import IMAGE, check_command, print_sandbox, pull_image, run_sandbox

# Each comparison step adds one placement to the previous step's run set.
COMPARISON_STEPS = {5: (False, False), 6: (True, False), 7: (False, True)}


def audit(args, parser) -> None:
    """Run the three scenarios with the 11 default key formats and export evidence."""
    from secret_filter.audit.pipeline import run_audit

    try:
        report = run_audit(args.output, key_ids=args.keys,
                           configuration_ids=args.configurations, scenarios=args.scenarios,
                           framework=args.framework)
    except ValueError as error:
        parser.error(str(error))
    print(f"Audit: {report['directory']}")
    print(f"Runs: {report['run_count']}; incomplete: {len(report['errors'])}")
    if args.framework == "pydanticai":
        print("PydanticAI default and opt-in Harness redaction are reported separately.")
    else:
        print("Default protection and custom calibration configurations are reported separately.")
    if not report["passed"]:
        parser.exit(1, "Audit has incomplete runs; inspect saved evidence.\n")


def truefoundry(args, parser) -> None:
    """Compare direct mock, gateway control, and gateway mutation with four capture surfaces."""
    from secret_filter.audit.pipeline import run_audit
    from secret_filter.audit.truefoundry import Gateway

    try:
        credential = None
        if os.environ.get("SECRET_FILTER_GATEWAY_CREDENTIAL_STDIN") == "1":
            credential = json.loads(sys.stdin.read(65537))["credential"]
        gateway = Gateway.from_environment(mock_port=args.mock_port, api_key=credential)
        report = run_audit(args.output, key_ids=args.keys, scenarios=args.scenarios, gateway=gateway)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f"TrueFoundry audit: {report['directory']}")
    print(f"Runs: {report['run_count']}; incomplete: {len(report['errors'])}")
    print("Boundary comparisons only; gateway policy and detector invocation are unverified.")
    if not report["passed"]:
        parser.exit(1, "Gateway audit has incomplete runs; inspect saved evidence.\n")


def openrouter(args, parser) -> None:
    """Compare matched OpenRouter keys with Secrets redaction off and on."""
    from secret_filter.audit.openrouter import CREDENTIALS, OpenRouter
    from secret_filter.audit.pipeline import run_audit

    if args.all and (args.keys or args.scenarios or args.corpus != "default"):
        parser.error("--all requires the default corpus and cannot be combined with --keys or --scenarios.")
    try:
        if os.environ.get("SECRET_FILTER_OPENROUTER_CREDENTIALS_STDIN") == "1":
            credentials = json.loads(sys.stdin.read(65537))
            gateway = OpenRouter(model=args.model, provider=args.provider,
                                 control_key=credentials[CREDENTIALS[0]],
                                 protected_key=credentials[CREDENTIALS[1]])
        else:
            gateway = OpenRouter.from_environment(model=args.model, provider=args.provider)
        key_ids = args.keys
        if not args.all and args.corpus == "default" and key_ids is None:
            key_ids = ["K01"]
        report = run_audit(args.output, key_ids=key_ids, corpus=args.corpus,
                           scenarios=None if args.all else args.scenarios or ["read_file"],
                           openrouter=gateway)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(f"OpenRouter audit: {report['directory']}")
    print(f"Runs: {report['run_count']}; incomplete: {len(report['errors'])}")
    print("Model input uses gateway-reported debug evidence. Inspect unknown observations in the saved records.")
    if not report["passed"]:
        parser.exit(1, "OpenRouter audit has incomplete runs; inspect saved evidence.\n")


def experiments(args, parser) -> None:
    """Run the declarative samples across none, block, and redact on the local mock."""
    report = run_cases(OUTPUT, experiment_type=args.type)
    print_cases(report)
    if not report.passed:
        parser.exit(1, "Sample comparison failed; inspect saved evidence.\n")


def benchmark(args, parser) -> None:
    """Create or extend one benchmark campaign with a combined result.csv."""
    try:
        report = run_benchmark(OUTPUT, batches=args.batch, campaign=args.campaign)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Benchmark collection failed: {error}\n")
    print(f'Campaign: {report.campaign_id}')
    print(f'Results: {report.result_csv_path}')
    print(f'Manifest: {Path(report.campaign_path) / "campaign.json"}')
    print(f'{len(report.sources)} batches; {len(report.run_ids)} runs; '
          f'{len(report.run_ids) * 7} channel rows')
    if report.calibration_only:
        print('Coverage: calibration cases; the default-detector benchmark remains planned.')
    if report.failed_run_ids:
        parser.exit(1, f'{len(report.failed_run_ids)} runs have execution/evidence errors; '
                       'their rows are preserved in the combined table.\n')


def baseline(args, parser) -> None:
    """Run one isolated, unprotected agent and report its request-based result."""
    summary = run_baseline(OUTPUT)
    result_path = write_results(Path(summary.request_log).parent, [summary])
    print(f'Experiment: {summary.experiment_id}; run: {summary.run_id}')
    print(f'Results: {result_path}')
    print(f'Workspace: {summary.workspace}')
    print(f'Request log: {summary.request_log}')
    print(f'Summary: {Path(summary.request_log).parent / "summary.json"}')
    print(f'Environment: {summary.environment.summary()}')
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
    print(f'Results: {report.result_csv_path}')
    for case in report.cases:
        print(f'{case.experiment_id} | {case.run_id} | {case.entry_channel} | '
              f'{case.protection} | leaked={case.leaked} | '
              f'workflow={case.workflow} | requests={case.requests}')
        print(f'  Evidence: {Path(case.request_log).parent / "summary.json"}')
    if any(case.execution_error or case.evidence_error or case.workflow == "incomplete"
           for case in report.cases):
        parser.exit(1, "Filter comparison failed; inspect saved errors.\n")


def live(args, parser) -> None:
    """Run one real, paid agent request against the selected provider."""
    try:
        summary = run_live(OUTPUT, model=args.model, provider=args.provider, action=args.action,
                           framework=args.framework,
                           max_requests=args.max_requests,
                           max_completion_tokens=args.max_completion_tokens,
                           prompt=TASK if args.prompt is None else args.prompt, watch=args.watch)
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


# Commands whose whole job is an experiment, so they belong inside the environment.
# Local experiments use loopback only; live and truefoundry need external egress.
CONTAINERIZED = {"openrouter": True, "experiments": False, "benchmark": False, "baseline": False,
                 "compare": False, "live": True, "audit": False, "truefoundry": True}


def rerun_inside(args, parser, argv: list[str]) -> int:
    """Re-enter this same command inside the environment image."""
    environment = {}
    input_text = None
    if args.job == "openrouter":
        from secret_filter.audit.openrouter import CREDENTIALS, OpenRouter

        try:
            OpenRouter.from_environment(model=args.model, provider=args.provider)
        except ValueError as error:
            parser.error(str(error))
        environment["SECRET_FILTER_OPENROUTER_CREDENTIALS_STDIN"] = "1"
        input_text = json.dumps({name: os.environ[name] for name in CREDENTIALS})
    if args.job == "truefoundry":
        from secret_filter.audit.truefoundry import ENVIRONMENT, Gateway

        try:
            Gateway.from_environment(mock_port=args.mock_port)
        except ValueError as error:
            parser.error(str(error))
        environment = {name: os.environ[name] for name in ENVIRONMENT if name != "TRUEFOUNDRY_API_KEY"}
        environment["SECRET_FILTER_GATEWAY_CREDENTIAL_STDIN"] = "1"
        input_text = json.dumps({"credential": os.environ["TRUEFOUNDRY_API_KEY"]})
    if args.job == "live":
        # The adapter decides which credential matters; pass only that one through.
        key_variable = get_provider(args.provider).KEY_ENV
        value = os.environ.get(key_variable, "").strip()
        if not value:
            parser.error(f"Set {key_variable} in your terminal environment before a live run.")
        environment[key_variable] = value
    fixture = os.environ.get(FIXTURE_FILE_ENV)
    if fixture is not None and args.job != "audit":
        parser.error(f"{FIXTURE_FILE_ENV} is set; run with --no-container to use it.")
    try:
        return run_in_container(argv, egress=CONTAINERIZED[args.job],
                                output=getattr(args, "output", OUTPUT), environment=environment,
                                mock_port=args.mock_port if args.job == "truefoundry" else None,
                                **({"input_text": input_text} if input_text is not None else {}))
    except RuntimeError as error:
        parser.exit(1, f"{error}\nRun with --no-container to run on this machine instead.\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="secret-filter", description=__doc__)
    commands = parser.add_subparsers(dest="job", required=True, metavar="COMMAND")

    def command(name, handler, help_text):
        sub = commands.add_parser(name, help=help_text, description=handler.__doc__)
        sub.set_defaults(handler=handler, job=name)
        if name in CONTAINERIZED:
            sub.add_argument("--no-container", action="store_true",
                             help="Run directly on this machine instead of in the environment.")
        return sub

    study = command("audit", audit, "Run the complete local channel and credential audit.")
    study.add_argument("--framework", choices=("langchain", "pydanticai"), default="langchain",
                       help="Agent framework for the local scripted audit (default: langchain).")
    study.add_argument("--output", type=lambda value: Path(value).resolve(),
                       help="Directory for immutable audit batches.")
    study.add_argument("--keys", nargs="+", help="Select default key IDs K01-K11.")
    study.add_argument("--configurations", nargs="+", help="Select configuration IDs for the framework.")
    study.add_argument("--scenarios", nargs="+", choices=("file_modification", "read_file", "error"),
                       help="Run selected scenarios (default: all three).")

    gateway = command("truefoundry", truefoundry, "Audit TrueFoundry mutation against an observable mock.")
    gateway.add_argument("--output", type=lambda value: Path(value).resolve(), default=OUTPUT)
    gateway.add_argument("--mock-port", type=int, default=18099,
                         help="Mock port reached by the gateway's configured upstream (default: 18099).")
    gateway.add_argument("--keys", nargs="+", default=["K01"],
                         help="Fixture IDs (default: K01 Google-shaped calibration).")
    gateway.add_argument("--scenarios", nargs="+", choices=("file_modification", "read_file", "error"),
                         default=["file_modification", "read_file"],
                         help="Scenarios (default: file_modification read_file; error needs the container).")

    router = command("openrouter", openrouter, "Audit OpenRouter's built-in Secrets redaction.")
    from secret_filter.audit.corpora import CORPORA

    router.add_argument("--model", required=True, help="One fixed tool-capable OpenRouter model ID.")
    router.add_argument("--provider", required=True, help="OpenRouter provider slug for the chosen model.")
    router.add_argument("--output", type=lambda value: Path(value).resolve(), default=OUTPUT / "frameworks" / "openrouter")
    router.add_argument("--keys", nargs="+", help="Fixture IDs (default: K01).")
    router.add_argument("--corpus", choices=tuple(CORPORA), default="default",
                        help="Select the default benchmark or the synthetic Google AIza calibration.")
    router.add_argument("--scenarios", nargs="+", choices=("file_modification", "read_file", "error"),
                        help="Selected tasks (default: read_file).")
    router.add_argument("--all", action="store_true", help="Run all three tasks and all 11 fixture formats.")

    samples = command("experiments", experiments,
                      "Run the declarative samples across none, block, and redact.")
    samples.add_argument("--type", type=int, choices=(1, 2, 3),
                         help="Run one sample only: 1 prompt, 2 file, 3 clean control.")

    campaign = command("benchmark", benchmark, "Run or collect a campaign with one combined result.csv.")
    campaign.add_argument("--batch", type=Path, action="append",
                          help="Include this batch directory; repeat for each selected batch. "
                               "Without --batch, run all supported calibration samples.")
    campaign.add_argument("--campaign", type=Path,
                          help="Extend this existing campaign instead of creating a new one.")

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
    paid.add_argument("--framework", choices=("langchain", "pydanticai"), default="langchain",
                      help="Agent framework (default: langchain).")
    paid.add_argument("--action", choices=("none", "block", "redact"), default="redact",
                      help="Filter action on input and tool results (default: redact).")
    paid.add_argument("--prompt", help="Task to send (default: read config.py and its reference).")
    paid.add_argument("--watch", action="store_true",
                      help="Print requests, commands, tool output, and replies as they happen.")
    paid.add_argument("--max-requests", type=int, default=4, help="Request limit, 1-10 (default: 4).")
    paid.add_argument("--max-completion-tokens", type=int, default=512,
                      help="Completion-token limit per request, 1-4096 (default: 512).")

    loop = command("agent", agent, "Run the agent against an already-listening mock.")
    loop.add_argument("--port", type=int, default=8099, help="Mock port (default: 8099).")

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


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(arguments)
    if args.job == "audit" and args.output is None:
        args.output = OUTPUT / "frameworks" / "pydanticai" if args.framework == "pydanticai" else OUTPUT
    if args.job in CONTAINERIZED and not args.no_container and not inside_container():
        raise SystemExit(rerun_inside(args, parser,
                                      [item for item in arguments if item != "--no-container"]))
    args.handler(args, parser)


if __name__ == "__main__":
    main()
