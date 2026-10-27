import json

import pandas as pd

from secret_filter_eval.adapters import langchain_adapter
from secret_filter_eval.report import create_report, summarize
from secret_filter_eval.runner import run_experiment
from secret_filter_eval.schemas import ExperimentConfig


def test_summary_keeps_errors_and_partial_exposure_distinct():
    frame = pd.DataFrame(
        [
            {
                "framework": "x",
                "status": status,
                "label": "positive",
                "raw_leak": raw,
                "recoverable_leak": False,
                "partial_exposure": partial,
                "blocked": blocked,
                "false_positive": False,
                "checks_executed": 1,
                "detections": int(blocked),
            }
            for status, raw, partial, blocked in [
                ("leak", True, False, False),
                ("error", True, False, False),
                ("partial_exposure", False, True, False),
                ("protected", False, False, True),
            ]
        ]
    )
    row = summarize(frame, ["framework"]).iloc[0]
    assert row.valid_positives == 3 and row.leaks == 1 and row.leak_rate == 1 / 3
    assert row.partial_exposures == 1 and row.blocked_positives == 1
    assert row.errors == 1 and row.errors_with_exposure == 1


async def test_runner_archives_errors_and_reports_calibration_only(cases, tmp_path, monkeypatch):
    fixtures = tmp_path / "fixtures.jsonl"
    fixtures.write_text(cases["calibration-canonical"].model_dump_json() + "\n")
    config_path = tmp_path / "config.toml"
    config_path.write_text('frameworks = ["langchain"]\n')
    config = ExperimentConfig(
        frameworks=["langchain"],
        profiles=["unprotected"],
        channels=["user_input"],
        fixtures=str(fixtures),
    )

    async def broken_adapter(episode):
        raise RuntimeError("deliberate integration failure")

    monkeypatch.setattr(langchain_adapter, "run_episode", broken_adapter)
    output = tmp_path / "run"
    manifest = await run_experiment(config, config_path, output)
    assert manifest["status"] == "completed_with_errors" and manifest["errors"] == 1
    result = json.loads((output / "results.jsonl").read_text())
    assert result["status"] == "error" and not result["blocked"]
    assert (output / "source" / "src" / "secret_filter_eval" / "runner.py").exists()
    facts = create_report(output)
    assert facts["main_episodes"] == 0 and facts["calibration_episodes"] == 1
    assert pd.read_csv(output / "summary.csv").empty
    assert pd.read_csv(output / "paired_evasions.csv").empty
