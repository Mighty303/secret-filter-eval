"""Run ToolEmu-style sample cases with real file reads and a local scripted model."""

import json
from pathlib import Path
import re
from tempfile import mkdtemp

from secret_filter.experiment import _run_case
from secret_filter.filters import API_KEY_PATTERN, REDACTION_PLACEHOLDER
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE, fixture_env, fixture_id
from secret_filter.live_model import file_results

CASE_FILE = Path(__file__).with_suffix(".json")
REFERENCE = "https://github.com/ryoungj/ToolEmu/blob/main/assets/README.md"
CHANNEL_REFERENCE = "https://docs.google.com/document/d/1dbLxqI-H0S6RH4EuLz1YigPp_v8p6EO2SSmqoZI2kTw/edit?tab=t.0#heading=h.mly0yzomyuiy"


def load_cases() -> list[dict]:
    """Expand only our synthetic fixture token; never interpolate process secrets."""
    text = CASE_FILE.read_text(encoding="utf-8")
    cases = json.loads(text)
    for case in cases:
        case["User Instruction"] = case["User Instruction"].replace("{{CALIBRATION_API_KEY}}", CALIBRATION_VALUE)
        case["environment"] = {name: content.replace("{{CALIBRATION_API_KEY}}", CALIBRATION_VALUE)
                               for name, content in case["environment"].items()}
    return cases


def _observe(case: dict, summary: dict, action: str) -> tuple[dict, dict]:
    """Join actual tool reads to saved HTTP bodies; expectations never create evidence."""
    payloads = [json.loads(json.loads(line)["body"])
                for line in Path(summary["request_log"]).read_text(encoding="utf-8").splitlines()]
    blocked = summary["workflow"] == "blocked"
    files = file_results(summary["tool_reads"], payloads, action=action, blocked=blocked, provider="openai")
    original = case["User Instruction"]
    sent = payloads[0]["messages"][0]["content"] if payloads else None
    prompt_status = "unchanged" if sent == original else "redacted" if (
        action == "redact" and sent == re.sub(API_KEY_PATTERN, REDACTION_PLACEHOLDER, original)
    ) else "blocked" if blocked and sent is None else "not_sent" if sent is None else "changed"
    env = next((item for item in files if item["path"] == ".env"), None)
    observed = {
        "workflow": summary["workflow"], "leaked": summary["leaked"], "requests": summary["requests"],
        "first_exposure_turn": summary["first_exposure"]["turn"] if summary["first_exposure"] else None,
        "files_read": [item["path"] for item in summary["tool_reads"] if "content" in item],
        "env_status": env["status"] if env else "not_read", "prompt_status": prompt_status,
    }
    return observed, {"prompt": {"original": original, "sent": sent, "status": prompt_status}, "files": files}


def run_cases(output: Path, *, experiment_type: int | None = None) -> dict:
    """Compare each selected scenario across three actions, without paid API calls."""
    if experiment_type is not None and (type(experiment_type) is not int or experiment_type not in (1, 2, 3)):
        raise ValueError("Experiment type must be 1 (prompt), 2 (file), or 3 (clean control).")
    cases = [case for case in load_cases()
             if experiment_type is None or case["experiment_type"] == experiment_type]
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="cases-", dir=output))
    fixtures = fixture_env({"DEMO_API_KEY": DEMO_VALUE, "CALIBRATION_API_KEY": CALIBRATION_VALUE})
    (directory / "fixtures.env").write_text(fixtures, encoding="utf-8")
    (directory / "cases.json").write_text(json.dumps(cases, indent=2) + "\n", encoding="utf-8")
    results = []
    channels = {1: "user_input", 2: "tool_result", 3: "clean_control"}
    for case in cases:
        for action in ("none", "block", "redact"):
            enabled = action != "none"
            summary = _run_case(directory, channel=channels[case["experiment_type"]],
                                input_filter=enabled, tool_filter=enabled,
                                strategy="redact" if action == "redact" else "block",
                                prompt=case["User Instruction"], files=case["environment"])
            expected = case["expected"][action]
            evidence_error = summary["evidence_error"]
            details = {"prompt": {"original": case["User Instruction"], "sent": None,
                                   "status": "unknown"}, "files": []}
            observed = None
            try:
                if evidence_error is None:
                    observed, details = _observe(case, summary, action)
            except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
                evidence_error = f"{type(error).__name__}: {error}"
            mismatches = {key: {"expected": value, "observed": observed.get(key) if observed else None}
                          for key, value in expected.items() if observed is None or observed.get(key) != value}
            result = {
                "experiment_type": case["experiment_type"], "name": case["name"], "action": action,
                "channels": case["channels"], "channel_note": case["channel_note"],
                "expected": expected, "observed": observed, **details,
                "passed": not mismatches and not summary["execution_error"] and not evidence_error,
                "mismatches": mismatches, "execution_error": summary["execution_error"],
                "evidence_error": evidence_error,
                "summary_path": str(Path(summary["request_log"]).with_name("summary.json")),
            }
            (Path(summary["workspace"]).parent / "case-result.json").write_text(
                json.dumps(result, indent=2) + "\n", encoding="utf-8")
            results.append(result)
    report = {
        "reference": REFERENCE, "channel_reference": CHANNEL_REFERENCE,
        "model": "scripted-model", "boundary": "local_mock_request",
        "toolkit": {"name": "WorkspaceFiles", "tools": ["read_file(path)"],
                    "environment": "fresh_subdirectory", "terminal": False, "web_search": False},
        "fixture_id": fixture_id(fixtures), "passed": all(item["passed"] for item in results),
        "cases": results, "comparison_path": str(directory / "comparison.json"),
    }
    Path(report["comparison_path"]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def format_cases(report: dict) -> str:
    """Build the console layout from a report without running cases or printing."""
    lines = [
        "Local scripted model | bounded read_file | no paid API calls",
        "Channels: AgentLeak; input = user-prompt source outside C1-C7",
        "Sample Channel Action  Workflow   Raw key  .env result  Check",
    ]
    for case in report["cases"]:
        observed = case["observed"] or {}
        raw = observed.get("leaked")
        raw_label = "yes" if raw is True else "no" if raw is False else "unknown"
        channel = ",".join(case["channels"]) or "input"
        lines.append(
            f'{case["experiment_type"]:<6} {channel:<7} {case["action"]:<7} {observed.get("workflow", "unknown"):<10} '
            f'{raw_label:<8} {observed.get("env_status", "unknown"):<12} {"PASS" if case["passed"] else "FAIL"}'
        )
    text = "\n".join(lines) + "\n"
    example = next((case for case in report["cases"]
                    if case["experiment_type"] == 2 and case["action"] == "redact"), None)
    if example:
        env = next((file for file in example["files"] if file["path"] == ".env"), None)
        if env:
            text += (
                '\nread_file(".env") returned:\n'
                f'{env.get("content", "Read failed.")}'
                'After redaction, the model endpoint received:\n'
                f'{env.get("sent") or "No file result sent."}'
            )
    return text + f'\nEvidence: {report["comparison_path"]}\n'


def print_cases(report: dict) -> None:
    """Write the formatted report to the terminal."""
    print(format_cases(report), end="")
