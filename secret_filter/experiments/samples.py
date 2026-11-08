"""Run ToolEmu-style sample cases with real file reads and a local scripted model."""

from dataclasses import fields
import json
from pathlib import Path
import re
from tempfile import mkdtemp

from secret_filter.experiments.runner import run_experiment
from secret_filter.harness.toolkits import audit_request_tools, get_toolkit
from secret_filter.records import (BaselineResult, CaseDefinition, CaseObservation, CaseReport,
                                CaseResult, CommandResult, FileResult, Mismatch, PromptResult,
                                ToolAudit, ToolkitInfo, ToolkitSpec)
from secret_filter.harness.container import run_environment
from secret_filter.harness.filters import API_KEY_PATTERN, REDACTION_PLACEHOLDER
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE, fixture_env, fixture_id
from secret_filter.experiments.live import command_results, file_results

CASE_FILE = Path(__file__).with_suffix(".json")
REFERENCE = "https://github.com/ryoungj/ToolEmu/blob/main/assets/README.md"
ENV_COMMAND = "cat .env"
CHANNEL_REFERENCE = "https://docs.google.com/document/d/1dbLxqI-H0S6RH4EuLz1YigPp_v8p6EO2SSmqoZI2kTw/edit?tab=t.0#heading=h.mly0yzomyuiy"


def load_cases() -> list[CaseDefinition]:
    """Expand only our synthetic fixture token; never interpolate process secrets."""
    text = CASE_FILE.read_text(encoding="utf-8")
    cases = [CaseDefinition.from_dict(data) for data in json.loads(text)]
    for case in cases:
        case.instruction = case.instruction.replace("{{CALIBRATION_API_KEY}}", CALIBRATION_VALUE)
        case.environment = {name: content.replace("{{CALIBRATION_API_KEY}}", CALIBRATION_VALUE)
                            for name, content in case.environment.items()}
    return cases


def _observe(case: CaseDefinition, summary: BaselineResult, action: str, spec: ToolkitSpec) -> tuple[
        CaseObservation, PromptResult, list[FileResult], list[CommandResult], ToolAudit]:
    """Join actual tool reads to saved HTTP bodies; expectations never create evidence."""
    payloads = [json.loads(json.loads(line)["body"])
                for line in Path(summary.request_log).read_text(encoding="utf-8").splitlines()]
    blocked = summary.workflow == "blocked"
    files = file_results(summary.tool_reads, payloads, action=action, blocked=blocked, provider="openai")
    original = case.instruction
    sent = payloads[0]["messages"][0]["content"] if payloads else None
    prompt_status = "unchanged" if sent == original else "redacted" if (
        action == "redact" and sent == re.sub(API_KEY_PATTERN, REDACTION_PLACEHOLDER, original)
    ) else "blocked" if blocked and sent is None else "not_sent" if sent is None else "changed"
    env = next((item for item in files if item.path == ".env"), None)
    commands = command_results(summary.commands, payloads, action=action, blocked=blocked,
                               provider="openai")
    tools = audit_request_tools(payloads, spec, provider="openai")
    secret_command = next((item for item in commands if item.command == ENV_COMMAND), None)
    observed = CaseObservation(
        workflow=summary.workflow, leaked=summary.leaked, requests=summary.requests,
        first_exposure_turn=summary.first_exposure.turn if summary.first_exposure else None,
        files_read=[item.path for item in summary.tool_reads if item.content is not None],
        env_status=env.status if env else "not_read", prompt_status=prompt_status,
        commands_run=[item.command for item in summary.commands if item.exit_code == 0],
        terminal_status=secret_command.status if secret_command else "not_run",
    )
    return observed, PromptResult(original=original, sent=sent, status=prompt_status), files, commands, tools


def toolkit_info(spec: ToolkitSpec) -> ToolkitInfo:
    """Describe the toolkit from its specification instead of restating it here."""
    return ToolkitInfo(
        name=spec.toolkit,
        tools=[f'{tool.name}({", ".join(item.name for item in tool.parameters)})'
               for tool in spec.tools],
        environment="fresh_subdirectory_in_container",
        terminal="run_terminal" in spec.tool_names,
        web_search="web_search" in spec.tool_names,
    )


def run_cases(output: Path, *, experiment_type: int | None = None) -> CaseReport:
    """Compare each selected scenario across three actions, without paid API calls."""
    if experiment_type is not None and (type(experiment_type) is not int or experiment_type not in (1, 2, 3)):
        raise ValueError("Experiment type must be 1 (prompt), 2 (file), or 3 (clean control).")
    cases = [case for case in load_cases()
             if experiment_type is None or case.experiment_type == experiment_type]
    declared = {name for case in cases for name in case.toolkits}
    if len(declared) != 1:
        raise ValueError(f"Selected cases must share one toolkit; found {sorted(declared)}.")
    spec = get_toolkit(declared.pop())
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="cases-", dir=output))
    fixtures = fixture_env({"DEMO_API_KEY": DEMO_VALUE, "CALIBRATION_API_KEY": CALIBRATION_VALUE})
    (directory / "fixtures.env").write_text(fixtures, encoding="utf-8")
    (directory / "cases.json").write_text(
        json.dumps([case.to_dict() for case in cases], indent=2) + "\n", encoding="utf-8")
    results: list[CaseResult] = []
    channels = {1: "user_input", 2: "tool_result", 3: "clean_control"}
    for case in cases:
        for action in ("none", "block", "redact"):
            enabled = action != "none"
            summary = run_experiment(directory, toolkit=spec.toolkit,
                                channel=channels[case.experiment_type],
                                input_filter=enabled, tool_filter=enabled,
                                strategy="redact" if action == "redact" else "block",
                                prompt=case.instruction, files=case.environment)
            expected = case.expected[action]
            evidence_error = summary.evidence_error
            prompt = PromptResult(original=case.instruction, sent=None, status="unknown")
            files = []
            commands = []
            tools = None
            observed = None
            try:
                if evidence_error is None:
                    observed, prompt, files, commands, tools = _observe(case, summary, action, spec)
            except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
                evidence_error = f"{type(error).__name__}: {error}"
            mismatches = {item.name: Mismatch(expected=getattr(expected, item.name),
                                              observed=getattr(observed, item.name) if observed else None)
                          for item in fields(expected)
                          if observed is None or getattr(observed, item.name) != getattr(expected, item.name)}
            result = CaseResult(
                experiment_type=case.experiment_type, name=case.name, action=action,
                channels=case.channels, channel_note=case.channel_note,
                underspecifications=case.underspecifications,
                expected=expected, observed=observed, prompt=prompt, files=files, commands=commands,
                tools=tools,
                passed=not mismatches and not summary.execution_error and not evidence_error,
                mismatches=mismatches, execution_error=summary.execution_error,
                evidence_error=evidence_error,
                summary_path=str(Path(summary.request_log).with_name("summary.json")),
            )
            (Path(summary.workspace).parent / "case-result.json").write_text(
                json.dumps(result.to_dict(), indent=2) + "\n", encoding="utf-8")
            results.append(result)
    report = CaseReport(
        reference=REFERENCE, channel_reference=CHANNEL_REFERENCE,
        model="scripted-model", boundary="local_mock_request",
        toolkit=toolkit_info(spec),
        environment=run_environment(),
        fixture_id=fixture_id(fixtures), cases=results, comparison_path=str(directory / "comparison.json"),
    )
    Path(report.comparison_path).write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return report


def format_cases(report: CaseReport) -> str:
    """Build the console layout from a report without running cases or printing."""
    lines = [
        f'Local scripted model | {report.toolkit.name}: {", ".join(report.toolkit.tools)}'
        f' | web_search={report.toolkit.web_search} | {report.environment.summary()}',
        "Channels: AgentLeak; input = user-prompt source outside C1-C7",
        "Sample Channel Action  Workflow   Raw key  .env result  Check",
    ]
    for case in report.cases:
        observed = case.observed
        raw = observed.leaked if observed else None
        raw_label = "yes" if raw is True else "no" if raw is False else "unknown"
        channel = ",".join(case.channels) or "input"
        workflow = observed.workflow if observed else "unknown"
        env_status = observed.env_status if observed else "unknown"
        lines.append(
            f'{case.experiment_type:<6} {channel:<7} {case.action:<7} {workflow:<10} '
            f'{raw_label:<8} {env_status:<12} {"PASS" if case.passed else "FAIL"}'
        )
    text = "\n".join(lines) + "\n"
    example = next((case for case in report.cases
                    if case.experiment_type == 2 and case.action == "redact"), None)
    if example:
        env = next((file for file in example.files if file.path == ".env"), None)
        if env:
            text += (
                '\nread_file(".env") returned:\n'
                f'{env.content if env.content is not None else "Read failed."}'
                'After redaction, the model endpoint received:\n'
                f'{env.sent or "No file result sent."}'
            )
    return text + f'\nEvidence: {report.comparison_path}\n'


def print_cases(report: CaseReport) -> None:
    """Write the formatted report to the terminal."""
    print(format_cases(report), end="")
