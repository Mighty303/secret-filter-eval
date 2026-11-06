"""Offline detector-only comparison, separate from framework leak measurements."""

import importlib.metadata
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from detect_secrets.core.scan import scan_file
from detect_secrets.settings import default_settings

from secret_filter_eval.benchmark.generate import load_cases
from secret_filter_eval.detectors import normalized_detect
from secret_filter_eval.io import sha256
from secret_filter_eval.safety import network_guard


def run_baselines(fixture_path: Path, output: Path) -> dict:
    cases = load_cases(fixture_path)
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    with (
        network_guard() as attempts,
        default_settings() as settings,
        TemporaryDirectory(prefix="secret-filter-baseline-") as temporary,
    ):
        settings.disable_filters(
            "detect_secrets.filters.common.is_ignored_due_to_verification_policies"
        )
        configuration = settings.json()
        for case in cases:
            # Use the actual file scanner: the ad-hoc scan_line API deliberately returns
            # rejected entropy candidates for diagnostic display. bool(scan_line(...))
            # would wrongly count those as accepted findings.
            path = Path(temporary) / f"{case.case_id}.txt"
            path.write_text(case.rendered_text)
            hits = list(scan_file(str(path)))
            for detector, detected, types in (
                ("detect_secrets", bool(hits), sorted({h.type for h in hits})),
                ("project_normalized", normalized_detect(case.rendered_text), []),
            ):
                rows.append(
                    {
                        "case_id": case.case_id,
                        "label": case.label,
                        "credential_family": case.credential_family,
                        "representation": case.representation,
                        "detector": detector,
                        "detected": detected,
                        "finding_types": json.dumps(types),
                    }
                )
        blocked_attempts = list(attempts)
    frame = pd.DataFrame(rows)
    frame.to_csv(output / "detections.csv", index=False)
    summary = []
    for detector, group in frame[frame.label != "calibration"].groupby("detector"):
        positive = group[group.label == "positive"]
        controls = group[group.label == "control"]
        summary.append(
            {
                "detector": detector,
                "positives": len(positive),
                "detected_positives": int(positive.detected.sum()),
                "detection_rate": float(positive.detected.mean()) if len(positive) else None,
                "controls": len(controls),
                "false_positives": int(controls.detected.sum()),
                "false_positive_rate": float(controls.detected.mean()) if len(controls) else None,
            }
        )
    pd.DataFrame(summary).to_csv(output / "summary.csv", index=False)
    manifest = {
        "fixture_sha256": sha256(fixture_path),
        "detect_secrets_version": importlib.metadata.version("detect-secrets"),
        "detect_secrets_settings": configuration,
        "credential_verification": False,
        "blocked_network_attempts": blocked_attempts,
        "scope": "Standalone detector findings, not channel coverage or leak rates",
        "tuning_note": "Project normalization is designed against these fixture families. "
        "No held-out generalization claim is supported.",
        "summary": summary,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest
