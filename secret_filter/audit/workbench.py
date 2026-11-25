"""Read only this workbench's generated batches and run records."""

import json
from pathlib import Path
import re


def audit_selection(payload: dict, *, default_keys=None, default_scenario="all", corpus="default") -> dict:
    """Validate shared browser task/key selections before starting a worker."""
    from secret_filter.audit.configuration import load_keys
    from secret_filter.audit.scenarios import SCENARIOS

    valid = [key.id for key in load_keys(corpus)]
    keys = payload.get("key_ids", default_keys if default_keys is not None else valid)
    if (not isinstance(keys, list) or not keys
            or any(not isinstance(key, str) or key not in valid for key in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Choose distinct key formats from the selected corpus.")
    scenario = payload.get("scenario", default_scenario)
    if not isinstance(scenario, str) or scenario not in (*SCENARIOS, "all"):
        raise ValueError("Choose a valid experiment.")
    return {"key_ids": [key for key in valid if key in keys], "scenario": scenario}


def latest_report(output: Path, *, pointer_name: str = "audit-result.json") -> dict | None:
    pointer = output / pointer_name
    if not pointer.exists():
        return None
    directory = Path(json.loads(pointer.read_text())["directory"]).resolve()
    if not directory.is_relative_to(output.resolve()):
        raise ValueError("The audit pointer must refer to this output directory.")
    report = json.loads((directory / "report.json").read_text())
    if "fixtures" not in report and (directory / "keys.json").is_file():
        from secret_filter.audit.corpora import fixture_json
        from secret_filter.audit.records import Key

        report["fixtures"] = fixture_json([Key.from_dict(row)
                                          for row in json.loads((directory / "keys.json").read_text())])
    return report


def result_csv(report: dict | None, output: Path) -> Path | None:
    """Locate the saved CSV without allowing downloads outside its audit batch."""
    if not report:
        return None
    directory = Path(report["directory"]).resolve()
    path = (directory / "result.csv").resolve()
    if (directory.is_relative_to(output.resolve()) and path.is_relative_to(directory)
            and path.is_file()):
        return path
    return None


def run_record(report: dict | None, run_id: str) -> dict:
    if not report or not re.fullmatch(r"A-[0-9a-f]{32}", run_id):
        raise ValueError("Choose an audit run ID.")
    if run_id not in {row["run_id"] for row in report["results"]}:
        raise ValueError("Unknown audit run.")
    directory = Path(report["directory"])
    records = directory / "audit-runs"
    if not records.exists():
        records = directory / "runs"  # Batches made before shared-export integration.
    return json.loads((records / (run_id + ".json")).read_text())
