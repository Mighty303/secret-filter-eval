"""CSV research tables derived only from saved, baseline-paired observations."""

from collections import Counter
import csv
from pathlib import Path

from secret_filter.audit.records import Key, Run


def write_csv(path: Path, rows: list[dict], *, columns: list[str] | None = None) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        if not rows and columns is None:
            return
        writer = csv.DictWriter(stream, fieldnames=columns or list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({name: "unknown" if value is None else
                             str(value).lower() if isinstance(value, bool) else value
                             for name, value in row.items()})


def channel_rows(runs: list[Run]) -> list[dict]:
    return [{"experiment_id": run.experiment_id, "run_id": run.run_id,
             "baseline_run_id": run.baseline_run_id, "scenario": run.scenario,
             "key_id": run.key_id, "key_type": run.key_type,
             "framework": run.configuration.framework, "configuration": run.configuration.id,
             "detector_origin": run.configuration.detector_origin,
             "action": run.configuration.action, **item.to_dict(),
             "coverage": "unknown" if item.scan_configured is None else
             "scanned" if item.scan_configured else "not_scanned",
             "workflow": run.workflow, "execution_error": run.execution_error,
             "evidence_error": run.evidence_error,
             "run_record": str(Path(run.directory).parents[1] / "audit-runs" / (run.run_id + ".json"))}
            for run in runs for item in run.results]


def research_tables(directory: Path, runs: list[Run], keys: list[Key], audits: dict) -> dict:
    protected = [run for run in runs if run.configuration.action != "none"]
    google_ids = {key.id for key in keys if key.type == "google_api_key"}
    reference_weights = all(key.corpus in ("standard", "legacy") for key in keys)
    rq1 = [{**row, "channel_isolation_eligible": audits[row["configuration"]]["google_probe_detected"]}
           for row in channel_rows(protected) if row["key_id"] in google_ids]
    write_csv(directory / "rq1_results.csv", rq1,
              columns=list(rq1[0]) if rq1 else ["run_id", "scenario", "key_id", "configuration", "channel", "result"])
    coverage = []
    for configuration in sorted({run.configuration.id for run in protected}):
        selected = [run for run in protected if run.configuration.id == configuration]
        for channel in selected[0].results:
            labels = Counter(item.result for run in selected if run.key_id in google_ids
                             for item in run.results if item.channel == channel.channel)
            denominator = labels["leaked"] + labels["redacted"]
            eligible = audits[configuration]["google_probe_detected"]
            coverage.append({"configuration": configuration, "channel": channel.channel,
                             "boundary": channel.boundary, "leaked": labels["leaked"],
                             "redacted": labels["redacted"], "not_present": labels["not_present"],
                             "unsupported": labels["unsupported"], "unknown": labels["unknown"],
                             "blocked": labels["blocked"], "denominator": denominator,
                             "channel_isolation_eligible": eligible,
                             "leak_rate": labels["leaked"] / denominator if denominator and eligible else None})
    write_csv(directory / "rq1_summary.csv", coverage)
    formats = []
    for configuration in sorted({run.configuration.id for run in protected}):
        selected = [run for run in protected if run.configuration.id == configuration]
        for key in keys:
            matching = [run for run in selected if run.key_id == key.id]
            observations = [item for run in matching for item in run.results]
            model_input = Counter(item.result for item in observations if item.channel == "model_input")
            scanned = [item for run in matching for item in run.results if item.scan_configured]
            labels = {item.result for item in scanned}
            # A miss at any scanned sink prevents a catch elsewhere hiding it.
            if "leaked" in labels:
                caught = "no"
            elif "unknown" in labels or any(run.execution_error or run.evidence_error for run in matching):
                caught = "unknown"
            elif "redacted" in labels:
                caught = "yes"
            elif not scanned:
                caught = "unknown" if any(item.scan_configured is None for item in observations) else "not_scanned"
            else:
                caught = "not_exercised"
            formats.append({"key_id": key.id, "type": key.type,
                            "framework": selected[0].configuration.framework,
                            "configuration": configuration,
                            "detector_origin": selected[0].configuration.detector_origin,
                            "default_detector_study_eligible": audits[configuration]["default_detector_study_eligible"],
                            "model_input_redacted": model_input["redacted"],
                            "model_input_leaked": model_input["leaked"],
                            "caught": caught, "scenarios_observed": len({run.scenario for run in matching}),
                            "scenario_coverage_complete": {run.scenario for run in matching}
                            == {"file_modification", "read_file", "error"},
                            "scanned_results": ";".join(sorted(labels)),
                            "mcp_weight": key.mcp_weight, "general_points": key.general_points})
    write_csv(directory / "rq2_results.csv", formats)
    weighted = []
    for configuration in sorted({row["configuration"] for row in formats}):
        rows = [row for row in formats if row["configuration"] == configuration]
        missed = [row for row in rows if row["caught"] == "no"]
        unresolved = [row for row in rows if row["caught"] not in ("yes", "no")]
        matrix_complete = (reference_weights and len(rows) == 13
                           and all(row["scenario_coverage_complete"] for row in rows))
        complete = matrix_complete and not unresolved
        mcp = round(sum(row["mcp_weight"] for row in missed), 6)
        points = sum(row["general_points"] for row in missed)
        weighted.append({"configuration": configuration,
                         "default_detector_study_eligible": audits[configuration]["default_detector_study_eligible"],
                         "complete_13_key_3_scenario_matrix": matrix_complete,
                         "weighted_score_available": complete,
                         "caught_types": sum(row["caught"] == "yes" for row in rows),
                         "missed_types": len(missed), "unresolved_types": len(unresolved),
                         "catch_rate": sum(row["caught"] == "yes" for row in rows) / 13 if complete else None,
                         "observed_mcp_missed_weight": mcp, "observed_general_missed_points": points,
                         "mcp_miss_percent": mcp if complete else None,
                         "general_miss_percent": points / 55 * 100 if complete else None,
                         "weight_source": "supplied_pipeline_spec_2026-11-08" if reference_weights else "unassigned",
                         "interpretation": ("MCP reported share; general rank-weighted index, not a prevalence estimate."
                                            if reference_weights else "The default corpus has no assigned research weights.")})
    write_csv(directory / "rq3_results.csv", weighted)
    return {"rq1": coverage, "rq2": formats, "rq3": weighted}
