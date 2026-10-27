import json

import pandas as pd

from secret_filter_eval.baseline import run_baselines


def test_baseline_uses_accepted_findings_not_diagnostic_candidates(cases, tmp_path):
    selected = [cases["control-000"], cases["github_pat-000-canonical"]]
    fixtures = tmp_path / "fixtures.jsonl"
    fixtures.write_text("".join(case.model_dump_json() + "\n" for case in selected))
    output = tmp_path / "baseline"
    manifest = run_baselines(fixtures, output)
    frame = pd.read_csv(output / "detections.csv")
    actual = frame[frame.detector == "detect_secrets"].set_index("case_id")
    assert not actual.loc["control-000", "detected"]
    assert actual.loc["github_pat-000-canonical", "detected"]
    assert not manifest["blocked_network_attempts"]
    assert not manifest["credential_verification"]
    assert json.loads((output / "manifest.json").read_text())["detect_secrets_settings"]
