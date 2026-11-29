"""Bridge observed audit runs to the shared result.csv/campaign contract.

This preserves observations; it never asks the older calibration exporter to
infer results for channels it does not measure.
"""

from importlib.metadata import version
import json
from pathlib import Path

from secret_filter.audit.configuration import filter_settings
from secret_filter.audit.records import Key, Run
from secret_filter.audit.runner import dump
from secret_filter.audit.scoring import INFERRED_FROM_FINAL_REPLY, occurrences
from secret_filter.experiments.results import write_result_rows
from secret_filter.records import AuditRun, BaselineResult, ChannelResult, FilterEvent, FirstExposure


def export_results(directory: Path, runs: list[Run], keys: list[Key]) -> Path:
    lookup = {key.id: key for key in keys}
    records = directory / "runs"
    records.mkdir(exist_ok=True)
    rows = []
    for run in runs:
        key = lookup[run.key_id]
        evidence = Path(run.directory)
        config = run.configuration
        model = next(item for item in run.results if item.channel == "model_input")
        first = None
        try:
            for turn, line in enumerate((evidence / "requests.jsonl").read_text().splitlines(), 1):
                request = json.loads(line)
                matches = occurrences(json.loads(request["body"]), key.value)
                if matches:
                    first = FirstExposure(request_id=request["request_id"], turn=turn, location=matches[0])
                    break
        except (OSError, ValueError, KeyError, TypeError):
            # The runner already records evidence errors. Export must not turn a
            # partially established result into a successful negative finding.
            pass
        settings = filter_settings(config)
        summary = BaselineResult(
            boundary=model.boundary, environment=run.environment, protection=config.id,
            entry_channel=run.scenario,
            langchain_version="" if config.framework == "pydanticai" else version("langchain"),
            filter=settings, matching="exact_after_json_transport_and_structured_content_decoding",
            target_value=key.value, workspace=str(evidence / "workspace"),
            request_log=str(evidence / "requests.jsonl"), response_log=str(evidence / "responses.jsonl"),
            requests=run.requests, workflow=run.workflow, leaked=model.exposed, first_exposure=first,
            detected=True if run.filter_events else None,
            filter_events=[FilterEvent(strategy=config.action, matches=event["matches"])
                           for event in run.filter_events], filter_error=None,
            execution_error=run.execution_error, evidence_error=run.evidence_error,
            tool_calls=run.tool_calls, experiment_id=run.experiment_id, run_id=run.run_id,
            prompt=run.prompt, input_files=run.input_files, fixture_id=run.fixture_hash,
            framework=config.framework, detector_origin=config.detector_origin, action=config.action,
            capture_surfaces=run.capture_surfaces)
        summary_path = evidence / "summary.json"
        dump(summary_path, summary.to_dict())
        results = [ChannelResult(
            batch_id=directory.name, experiment_id=run.experiment_id, run_id=run.run_id,
            baseline_run_id=run.baseline_run_id, scenario=run.scenario,
            key_id=run.key_id, key_type=run.key_type, framework=config.framework,
            detector_origin=config.detector_origin, action=config.action, protection=config.id,
            channel=item.channel, boundary=item.boundary, result=item.result,
            scan_configured=item.scan_configured, workflow=run.workflow, fixture_id=run.fixture_hash,
            evidence_source=INFERRED_FROM_FINAL_REPLY if item.observation_status == INFERRED_FROM_FINAL_REPLY else "",
            execution_error=run.execution_error, evidence_error=run.evidence_error,
            summary_path=str(summary_path), run_record_path=str(records / (run.run_id + ".json")),
        ) for item in run.results]
        record = AuditRun(experiment_id=run.experiment_id, run_id=run.run_id,
                          baseline_run_id=run.baseline_run_id, summary=summary, results=results)
        dump(records / (run.run_id + ".json"), record.to_dict())
        rows.extend(results)
    return write_result_rows(directory / "result.csv", rows)
