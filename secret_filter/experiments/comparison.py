"""Compare the same detector across user input and tool results (steps 5-7)."""

import json
from pathlib import Path
from tempfile import mkdtemp

from secret_filter.experiments.runner import run_experiment
from secret_filter.experiments.results import write_results
from secret_filter.harness.filters import FilterStrategy
from secret_filter.records import FilterComparison


def run_filter_comparison(
    output: Path, *, tool_results: bool = False, redaction: bool = False,
) -> FilterComparison:
    """Compare the same detector across user input and tool results."""
    output.mkdir(parents=True, exist_ok=True)
    prefix = "step7-" if redaction else "step6-" if tool_results else "step5-"
    directory = Path(mkdtemp(prefix=prefix, dir=output))
    placements: list[tuple[bool, bool, FilterStrategy]] = [(False, False, "block"), (True, False, "block")]
    if tool_results or redaction:
        placements.append((True, True, "block"))
    if redaction:
        placements.append((True, True, "redact"))
    cases = [run_experiment(directory, channel=channel, input_filter=input_filter,
                       tool_filter=tool_filter, strategy=strategy)
             for channel in ("user_input", "tool_result")
             for input_filter, tool_filter, strategy in placements]
    report = FilterComparison(comparison_path=str(directory / "comparison.json"), cases=cases,
                              result_csv_path=str(write_results(directory, cases)))
    Path(report.comparison_path).write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return report
