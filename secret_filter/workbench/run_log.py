"""Archive a finished workbench run and append the original research-log table."""

from collections.abc import Callable
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Lock


RUN_LOG_HEADER = """# Run log

Log every run used in the analysis. Add one row per run ID.

| Date | Run ID | File path | RQ | Framework | Experiment | Keys | Redaction | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
"""
RUN_LOG_LOCK = Lock()


def run_logged(run_id: str, run_log: Path) -> bool:
    try:
        return f"`{run_id}`" in run_log.read_text()
    except OSError:
        return False


def append_archive_log(folder: Path, source: Path, run_id: str, notes: str, *, repo: Path,
                       row: Callable[[str], str], credentials: tuple[str, ...] = ()) -> Path:
    with RUN_LOG_LOCK:
        return _append_archive_log(folder, source, run_id, notes, repo=repo, row=row, credentials=credentials)


def _append_archive_log(folder: Path, source: Path, run_id: str, notes: str, *, repo: Path,
                        row: Callable[[str], str], credentials: tuple[str, ...]) -> Path:
    if not isinstance(notes, str) or len(notes) > 300:
        raise ValueError("Notes must be at most 300 characters.")
    if not source.is_file():
        raise ValueError("This run has no results CSV yet.")
    run_log = repo / "docs" / "RUNS.md"
    if run_logged(run_id, run_log):
        raise RuntimeError("This run is already in the run log.")
    lines = (run_log.read_text() if run_log.exists() else RUN_LOG_HEADER).splitlines()
    table = [index for index, line in enumerate(lines) if line.startswith("|")]
    if len(table) < 2:
        raise ValueError("docs/RUNS.md has no run table.")
    if (repo / "results").resolve().is_relative_to(folder.resolve()):
        raise ValueError("The run folder must be outside results/.")
    secrets = tuple(secret for secret in credentials if secret)
    if any(secret in notes for secret in secrets):
        raise ValueError("Keep provider API keys out of run notes.")
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ValueError("Run evidence must not contain symbolic links.")
        if path.is_file() and any(secret.encode() in path.read_bytes() for secret in secrets):
            raise ValueError(f"A provider API key appears in {path.relative_to(folder)}; nothing was copied.")
    target = repo / "results" / f"{run_id}-results.csv"
    archive = target.parent / run_id
    if target.exists() or archive.exists():
        raise ValueError("An archive already exists for this run; nothing was overwritten.")
    lines.insert(table[-1] + 1, row(str(target.relative_to(repo))))
    target.parent.mkdir(parents=True, exist_ok=True)
    run_log.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".live-log-", dir=target.parent) as temporary:
        staging = Path(temporary)
        shutil.copytree(folder, staging / "evidence", ignore=shutil.ignore_patterns("*.tmp"))
        shutil.copy2(source, staging / "results.csv")
        (staging / "RUNS.md").write_text("\n".join(lines) + "\n")
        (staging / "evidence").rename(archive)
        try:
            (staging / "results.csv").rename(target)
            (staging / "RUNS.md").replace(run_log)
        except OSError:
            shutil.rmtree(archive)
            target.unlink(missing_ok=True)
            raise
    return target
