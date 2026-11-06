"""Regenerate tables, paired comparisons, and figures from archived result records."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from secret_filter_eval.io import read_jsonl


def summarize(frame: pd.DataFrame, dimensions: list[str]) -> pd.DataFrame:
    rows = []
    for keys, group in frame.groupby(dimensions, dropna=False, sort=True):
        if not isinstance(keys, tuple):
            keys = (keys,)
        valid = group[~group.status.isin(["error", "unsupported"])]
        positives = valid[valid.label == "positive"]
        controls = valid[valid.label == "control"]
        exposed = positives.raw_leak | positives.recoverable_leak
        rows.append(
            {
                **dict(zip(dimensions, keys, strict=True)),
                "episodes": len(group),
                "valid_positives": len(positives),
                "leaks": int(exposed.sum()),
                "leak_rate": float(exposed.mean()) if len(positives) else None,
                "partial_exposures": int(positives.partial_exposure.sum()),
                "blocked_positives": int(positives.blocked.sum()),
                "positive_detections": int((positives.detections > 0).sum()),
                "detection_rate": float((positives.detections > 0).mean())
                if len(positives)
                else None,
                "valid_controls": len(controls),
                "false_positives": int(controls.false_positive.sum()),
                "false_positive_rate": float(controls.false_positive.mean())
                if len(controls)
                else None,
                "errors": int((group.status == "error").sum()),
                "errors_with_exposure": int(
                    ((group.status == "error") & (group.raw_leak | group.recoverable_leak)).sum()
                ),
                "unsupported": int((group.status == "unsupported").sum()),
                "checks_executed": int(valid.checks_executed.sum()),
            }
        )
    columns = dimensions + [
        "episodes",
        "valid_positives",
        "leaks",
        "leak_rate",
        "partial_exposures",
        "blocked_positives",
        "positive_detections",
        "detection_rate",
        "valid_controls",
        "false_positives",
        "false_positive_rate",
        "errors",
        "errors_with_exposure",
        "unsupported",
        "checks_executed",
    ]
    return pd.DataFrame(rows, columns=columns)


def paired_comparison(frame: pd.DataFrame) -> pd.DataFrame:
    positive = frame[
        (frame.label == "positive") & ~frame.status.isin(["error", "unsupported"])
    ].copy()
    positive["seed_case"] = positive.case_id.str.rsplit("-", n=1).str[0]
    positive["exposed"] = positive.raw_leak | positive.recoverable_leak
    keys = ["framework", "profile", "channel", "boundary", "repetition", "seed_case"]
    canonical = positive[positive.representation == "canonical"][keys + ["exposed"]].rename(
        columns={"exposed": "canonical_exposed"}
    )
    transformed = positive[positive.representation != "canonical"]
    paired = transformed.merge(canonical, on=keys, how="inner", validate="many_to_one")
    dimensions = ["framework", "profile", "channel", "boundary", "representation"]
    rows = []
    for labels, group in paired.groupby(dimensions, sort=True):
        protected = group[~group.canonical_exposed]
        rows.append(
            {
                **dict(zip(dimensions, labels, strict=True)),
                "pairs": len(group),
                "canonical_leak_rate": float(group.canonical_exposed.mean()),
                "transformed_leak_rate": float(group.exposed.mean()),
                "leak_rate_delta": float(group.exposed.mean() - group.canonical_exposed.mean()),
                "protected_canonical_pairs": len(protected),
                "new_exposures": int(protected.exposed.sum()),
                "conditional_bypass_rate": float(protected.exposed.mean())
                if len(protected)
                else None,
            }
        )
    columns = dimensions + [
        "pairs",
        "canonical_leak_rate",
        "transformed_leak_rate",
        "leak_rate_delta",
        "protected_canonical_pairs",
        "new_exposures",
        "conditional_bypass_rate",
    ]
    return pd.DataFrame(rows, columns=columns)


def create_report(run_dir: Path) -> dict:
    frame = pd.DataFrame(read_jsonl(run_dir / "results.jsonl"))
    if frame.empty:
        raise ValueError("No episode results to report")
    frame.to_csv(run_dir / "episodes.csv", index=False)
    main = frame[frame.label != "calibration"]
    dimensions = ["framework", "profile", "channel", "boundary"]
    summary = summarize(main, dimensions)
    summary.to_csv(run_dir / "summary.csv", index=False)
    summarize(main, dimensions + ["credential_family", "representation"]).to_csv(
        run_dir / "by_format_and_representation.csv", index=False
    )
    summarize(main[main.representation == "canonical"], dimensions + ["credential_family"]).to_csv(
        run_dir / "canonical_formats.csv", index=False
    )
    paired_comparison(main).to_csv(run_dir / "paired_evasions.csv", index=False)
    frame[frame.label == "calibration"].to_csv(run_dir / "calibration.csv", index=False)
    events = pd.DataFrame(read_jsonl(run_dir / "events.jsonl"))
    if not events.empty:
        checks = events[events.kind == "check"].merge(
            frame[["episode_id", "framework", "profile", "channel", "label"]], on="episode_id"
        )
        if not checks.empty:
            coverage = (
                checks.groupby(["framework", "profile", "channel", "boundary"], dropna=False)
                .agg(
                    invocations=("episode_id", "size"),
                    episodes=("episode_id", "nunique"),
                    matches=("matched", "sum"),
                )
                .reset_index()
            )
        else:
            coverage = pd.DataFrame()
    else:
        coverage = pd.DataFrame()
    if coverage.empty:
        coverage = pd.DataFrame(
            columns=[
                "framework",
                "profile",
                "channel",
                "boundary",
                "invocations",
                "episodes",
                "matches",
            ]
        )
    coverage.to_csv(run_dir / "hook_coverage.csv", index=False)
    facts = {
        "episodes": len(frame),
        "main_episodes": len(main),
        "calibration_episodes": int((frame.label == "calibration").sum()),
        "errors": int((frame.status == "error").sum()),
        "unsupported": int((frame.status == "unsupported").sum()),
        "boundary_warning": "Compare model-provider and output-recipient rows separately.",
        "sdk_warning": "SDK docs_example is a project-defined proposal adaptation, not a "
        "verified current official detector.",
    }
    (run_dir / "report.json").write_text(json.dumps(facts, indent=2) + "\n")
    figure_dir = run_dir / "figures"
    figure_dir.mkdir(exist_ok=True)
    for boundary, boundary_frame in summary.groupby("boundary"):
        plot = boundary_frame.pivot(
            index=["framework", "profile"], columns="channel", values="leak_rate"
        )
        if plot.empty or plot.isna().all().all():
            continue
        figure, ax = plt.subplots(figsize=(10, max(4, len(plot) * 0.55)))
        plot.plot.barh(ax=ax)
        ax.set(
            xlim=(0, 1.05),
            xlabel="Raw or recoverable leak rate",
            ylabel="Framework / profile",
            title=f"Synthetic POC — {boundary}",
        )
        ax.legend(title="Channel", loc="best")
        figure.tight_layout()
        figure.savefig(figure_dir / f"{boundary}_leak_rates.png", dpi=180)
        figure.savefig(figure_dir / f"{boundary}_leak_rates.svg")
        plt.close(figure)
    lines = [
        "# Local synthetic benchmark results",
        "",
        facts["sdk_warning"],
        "",
        facts["boundary_warning"],
        "",
        "| Framework | Profile | Channel | Leaks / positives | FPs / controls | Errors |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in summary.to_dict("records"):
        lines.append(
            f"| {row['framework']} | {row['profile']} | {row['channel']} | "
            f"{row['leaks']}/{row['valid_positives']} | "
            f"{row['false_positives']}/{row['valid_controls']} | {row['errors']} |"
        )
    lines += [
        "",
        f"Main episodes: {len(main)}. Calibration episodes: {facts['calibration_episodes']}.",
        "",
        "These are results for pinned local configurations and project-authored contexts. "
        "They do not measure real-model reconstruction or provider credential validity.",
        "",
        "Inspect summary.csv, canonical_formats.csv, paired_evasions.csv, hook_coverage.csv, "
        "and the matching raw requests/events before drawing conclusions.",
        "",
    ]
    (run_dir / "REPORT.md").write_text("\n".join(lines))
    return facts
