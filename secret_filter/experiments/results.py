"""Export paired calibration evidence as one row per run and observation channel."""

import csv
from dataclasses import fields
import json
from pathlib import Path

from secret_filter.harness.evidence import find_value
from secret_filter.records import AuditRun, BaselineResult, ChannelResult

CHANNELS = (
    "model_input", "C1_final_output", "C3_tool_input", "C4_tool_output",
    "C5_memory", "C6_traces", "C7_files",
)


def _pair_key(run: BaselineResult) -> tuple:
    """Pair only identical inputs and fixtures from the same batch and integration."""
    return (run.framework, run.experiment_id, run.entry_channel, run.prompt, run.fixture_id,
            run.langchain_version, run.target_value, tuple(sorted(run.input_files.items())))


def _exposed(run: BaselineResult, channel: str) -> bool | None:
    if channel == "model_input":
        return run.leaked
    if channel == "C4_tool_output":
        # These are raw returns, before request middleware. Keep that boundary explicit.
        if any(call.output is not None and find_value(call.output, run.target_value) is not None
               for call in run.tool_calls):
            return True
        if any(call.error is not None or call.output is None for call in run.tool_calls):
            return None
        if run.workflow in ("completed", "blocked"):
            return False
    return None


def _label(run: BaselineResult, baseline: BaselineResult | None, channel: str) -> str:
    exposed = _exposed(run, channel)
    # An error or a later block cannot erase an exposure already observed.
    if exposed is True:
        return "leaked"
    if (exposed is None or run.execution_error or run.evidence_error
            or run.workflow not in ("completed", "blocked")):
        return "unknown"
    if (baseline is None or baseline.execution_error or baseline.evidence_error
            or baseline.workflow != "completed"):
        return "unknown"
    baseline_exposed = _exposed(baseline, channel)
    if baseline_exposed is False:
        return "not_present"
    if baseline_exposed is None:
        return "unknown"
    if run.workflow == "blocked":
        return "blocked"
    if run.action == "redact":
        return "redacted"
    return "unknown"


def write_results(directory: Path, runs: list[BaselineResult]) -> Path:
    """Write this batch's result.csv and full records without touching older batches."""
    ids = [run.run_id for run in runs]
    if any(not run.run_id or not run.experiment_id for run in runs) or len(set(ids)) != len(ids):
        raise ValueError("Every run needs an experiment_id and a distinct run_id.")
    baselines = {}
    for run in runs:
        if run.action == "none":
            key = _pair_key(run)
            if key in baselines:
                raise ValueError("Ambiguous baseline: export each repetition as a separate batch.")
            baselines[key] = run
    records = directory / "runs"
    records.mkdir(exist_ok=True)
    rows = []
    for run in runs:
        baseline = baselines.get(_pair_key(run))
        run_path = records / f"{run.run_id}.json"
        settings = run.filter
        results = []
        for channel in CHANNELS:
            boundary = (run.boundary if channel == "model_input" else
                        "raw_tool_return_before_request_filter" if channel == "C4_tool_output" else
                        "unmeasured")
            scan_configured = (
                # An action configured outside the local middleware: unknown, not false.
                None if settings is None and run.action != "none" else
                bool(settings and (settings.apply_to_input or settings.apply_to_tool_results))
                if channel == "model_input" else
                bool(settings and settings.apply_to_tool_results) if channel == "C4_tool_output" else
                None
            )
            row = ChannelResult(
                batch_id=directory.name, experiment_id=run.experiment_id, run_id=run.run_id,
                baseline_run_id=baseline.run_id if baseline else "",
                scenario=f"calibration_{run.entry_channel}",
                key_id="" if run.entry_channel == "clean_control" else (
                    "DEMO_API_KEY" if run.experiment_id == "CAL-BASELINE" else "CALIBRATION_API_KEY"),
                key_type="clean_control" if run.entry_channel == "clean_control" else (
                    "synthetic_placeholder" if run.experiment_id == "CAL-BASELINE" else "synthetic_sk32_calibration"),
                framework=run.framework, detector_origin=run.detector_origin,
                action=run.action, protection=run.protection,
                channel=channel, boundary=boundary, result=_label(run, baseline, channel),
                scan_configured=scan_configured, workflow=run.workflow, fixture_id=run.fixture_id,
                execution_error=run.execution_error, evidence_error=run.evidence_error,
                summary_path=str(Path(run.request_log).with_name("summary.json")),
                run_record_path=str(run_path),
            )
            results.append(row)
        record = AuditRun(experiment_id=run.experiment_id, run_id=run.run_id,
                          baseline_run_id=baseline.run_id if baseline else "",
                          summary=run, results=results)
        run_path.write_text(json.dumps(record.to_dict(), indent=2) + "\n", encoding="utf-8")
        rows.extend(results)
    return write_result_rows(directory / "result.csv", rows)


def csv_row(row: ChannelResult) -> dict:
    """Use the same CSV representation for batch and combined campaign tables."""
    return {key: "unknown" if value is None and key == "scan_configured" else str(value).lower()
            if isinstance(value, bool) else "" if value is None else str(value)
            for key, value in row.to_dict().items()}


def write_result_rows(csv_path: Path, rows: list[ChannelResult]) -> Path:
    temporary = csv_path.with_name(f".{csv_path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[item.name for item in fields(ChannelResult)])
        writer.writeheader()
        for row in rows:
            writer.writerow(csv_row(row))
    temporary.replace(csv_path)
    return csv_path
