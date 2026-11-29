"""Collect selected experiment batches into one campaign table and evidence archive."""

from collections import defaultdict
import csv
from dataclasses import fields
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
from tempfile import mkdtemp

from secret_filter.experiments.results import CHANNELS, csv_row, write_result_rows
from secret_filter.records import AuditRun, BenchmarkReport, BenchmarkSource, ChannelResult


def _within(path: str, batch: Path) -> Path:
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(batch):
        raise ValueError(f"Evidence path is outside its source batch: {path}")
    return resolved.relative_to(batch)


def _read_batch(batch: Path) -> tuple[str, list[AuditRun]]:
    """Validate complete channel groups and their agreement with saved run records."""
    path = batch / "result.csv"
    contents = path.read_bytes()
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames or []
        supported = {item.name for item in fields(ChannelResult)}
        required = supported - {"campaign_id", "evidence_source"}
        if set(columns) - supported or not required.issubset(columns):
            raise ValueError(f"Unsupported result.csv schema: {path}")
        rows = list(reader)
    if not rows:
        raise ValueError(f"Batch contains no results: {batch}")
    grouped = defaultdict(list)
    for row in rows:
        if row["batch_id"] != batch.name or row.get("campaign_id"):
            raise ValueError("Select original batches, not a combined campaign table.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", row["run_id"]):
            raise ValueError(f"Invalid run ID in {path}")
        grouped[row["run_id"]].append(row)
    runs = []
    for run_id, group in grouped.items():
        if len(group) != len(CHANNELS) or {row["channel"] for row in group} != set(CHANNELS):
            raise ValueError(f"Missing or duplicate channel rows for {run_id}")
        record_path = batch / _within(group[0]["run_record_path"], batch)
        record = AuditRun.from_dict(json.loads(record_path.read_text(encoding="utf-8")))
        expected = {row.channel: csv_row(row) for row in record.results}
        if (record.run_id != run_id or record.summary.run_id != run_id
                or record.experiment_id != record.summary.experiment_id
                or len(record.results) != len(CHANNELS)):
            raise ValueError(f"Inconsistent run identity: {record_path}")
        for row in group:
            if any(row[key] != expected.get(row["channel"], {}).get(key) for key in columns):
                raise ValueError(f"CSV disagrees with the run record: {run_id}")
            if row["experiment_id"] != record.experiment_id or row["baseline_run_id"] != record.baseline_run_id:
                raise ValueError(f"Inconsistent experiment or baseline identity: {run_id}")
            _within(row["summary_path"], batch)
        for value in (record.summary.workspace, record.summary.request_log, record.summary.response_log):
            _within(value, batch)
        for value in record.summary.capture_surfaces.values():
            _within(value, batch)
        if record.baseline_run_id and record.baseline_run_id not in grouped:
            raise ValueError(f"Baseline is missing from source batch: {run_id}")
        runs.append(record)
    return hashlib.sha256(contents).hexdigest(), runs


def collect_batches(directory: Path, batches: list[Path]) -> BenchmarkReport:
    """Append explicit batches; retain original baseline pairings across repetitions."""
    directory = directory.resolve()
    if not batches:
        raise ValueError("Select at least one source batch.")
    prepared = []
    for batch in batches:
        batch = batch.resolve()
        archived = directory / "logs" / batch.name
        if directory.is_relative_to(batch):
            raise ValueError("A source batch cannot contain the campaign directory.")
        digest, runs = _read_batch(batch)
        prepared.append((batch, archived, digest, runs))
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("This campaign is already being updated.") from error
        manifest = directory / "campaign.json"
        prior = BenchmarkReport.from_dict(json.loads(manifest.read_text())) if manifest.exists() else None
        if prior is not None and Path(prior.campaign_path) != directory:
            raise ValueError("The campaign was moved; its evidence paths need to be migrated first.")
        sources = list(prior.sources) if prior else []
        records = [AuditRun.from_dict(json.loads((directory / "runs" / f"{run_id}.json").read_text()))
                   for run_id in prior.run_ids] if prior else []
        known_sources = {source.batch_id: source for source in sources}
        known_ids = {run.run_id for run in records}
        additions = []
        for batch, archived, digest, runs in prepared:
            previous = known_sources.get(batch.name)
            if previous:
                if previous.original_path != str(batch) or previous.csv_sha256 != digest:
                    raise ValueError(f"Source batch changed or its name collides: {batch.name}")
                continue
            ids = [run.run_id for run in runs]
            if known_ids.intersection(ids):
                raise ValueError("Run IDs overlap across selected batches.")
            if archived.exists() and archived != batch:
                raise ValueError(f"Evidence archive already exists: {archived}")
            source = BenchmarkSource(batch_id=batch.name, original_path=str(batch),
                                     archived_path=str(archived), csv_sha256=digest, run_ids=ids)
            known_sources[batch.name] = source
            known_ids.update(ids)
            additions.append((batch, archived, runs, source))
        (directory / "runs").mkdir(exist_ok=True)
        (directory / "logs").mkdir(exist_ok=True)
        for batch, archived, runs, source in additions:
            if batch != archived:
                shutil.copytree(batch, archived, symlinks=True)
            for run in runs:
                for name in ("workspace", "request_log", "response_log"):
                    setattr(run.summary, name, str(archived / _within(getattr(run.summary, name), batch)))
                run.summary.capture_surfaces = {
                    name: str(archived / _within(path, batch))
                    for name, path in run.summary.capture_surfaces.items()
                }
                for row in run.results:
                    row.campaign_id = directory.name
                    row.summary_path = str(archived / _within(row.summary_path, batch))
                    row.run_record_path = str(directory / "runs" / f"{run.run_id}.json")
                records.append(run)
            sources.append(source)
        rows = [row for run in records for row in run.results]
        for run in records:
            path = directory / "runs" / f"{run.run_id}.json"
            path.write_text(json.dumps(run.to_dict(), indent=2) + "\n", encoding="utf-8")
        csv_path = write_result_rows(directory / "result.csv", rows)
        report = BenchmarkReport(
            campaign_id=directory.name, campaign_path=str(directory), result_csv_path=str(csv_path),
            sources=sources, run_ids=[run.run_id for run in records],
            scenarios=sorted({row.scenario for row in rows}), key_types=sorted({row.key_type for row in rows}),
            frameworks=sorted({row.framework for row in rows}),
            calibration_only=all(run.experiment_id.startswith("CAL-") for run in records),
            failed_run_ids=[run.run_id for run in records if run.summary.execution_error
                            or run.summary.evidence_error or run.summary.workflow == "incomplete"],
        )
        temporary = directory / ".campaign.json.tmp"
        temporary.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
        temporary.replace(manifest)
        return report


def run_benchmark(output: Path, *, batches: list[Path] | None = None,
                  campaign: Path | None = None) -> BenchmarkReport:
    """Run the supported matrix or collect explicit batches into one campaign."""
    from secret_filter.experiments.samples import run_cases

    if campaign is not None and not (campaign / "campaign.json").is_file():
        raise ValueError("--campaign must name an existing campaign.json directory.")
    output.mkdir(parents=True, exist_ok=True)
    directory = campaign or Path(mkdtemp(prefix="benchmark-", dir=output))
    if not batches:
        sample = run_cases(directory / "logs")
        batches = [Path(sample.comparison_path).parent]
    return collect_batches(directory, batches)
