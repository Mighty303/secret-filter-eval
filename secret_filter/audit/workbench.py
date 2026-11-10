"""Read only this workbench's generated batches and run records."""

import json
from pathlib import Path
import re


def latest_report(output: Path) -> dict | None:
    pointer = output / "audit-result.json"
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
