"""Publish exactly one archived run to origin's default branch."""

import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import quote, urlsplit

from secret_filter.workbench.run_log import RUN_LOG_HEADER

PUBLISH_LOCK = Lock()


class PublicationError(RuntimeError):
    pass


def git(directory: Path, *arguments: str, check: bool = True):
    try:
        result = subprocess.run(["git", "-C", str(directory), *arguments], capture_output=True,
                                text=True, timeout=30,
                                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired):
        raise PublicationError("GitHub publishing could not finish. Check Git access and your connection, then retry. Your saved evidence is preserved.") from None
    if check and result.returncode:
        raise PublicationError("GitHub publishing failed. Check Git authentication and write access to the repository's default branch, then retry. Your saved evidence is preserved.")
    return result


def repository_url(origin: str) -> str:
    if origin.startswith("git@github.com:"):
        return "https://github.com/" + origin.split(":", 1)[1].removesuffix(".git")
    parsed = urlsplit(origin)
    if parsed.hostname == "github.com":
        return "https://github.com/" + parsed.path.strip("/").removesuffix(".git")
    return ""


def log_row(text: str, run_id: str) -> str | None:
    return next((line for line in text.splitlines()
                 if line.startswith("|") and len(line.split("|")) > 2
                 and line.split("|")[2].strip() == f"`{run_id}`"), None)


def publish_saved_run(repo: Path, run_id: str) -> dict:
    """Use a private Git index so publishing never stages the user's other edits."""
    with PUBLISH_LOCK:
        return _publish_saved_run(repo, run_id)


def _publish_saved_run(repo: Path, run_id: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", run_id):
        raise PublicationError("Choose a saved run ID.")
    archive = repo / "results" / run_id
    csv = repo / "results" / f"{run_id}-results.csv"
    local_log = repo / "docs" / "RUNS.md"
    if not archive.is_dir() or not csv.is_file() or not local_log.is_file():
        raise PublicationError("The saved run is missing its log entry, CSV, or evidence folder.")
    row = log_row(local_log.read_text(encoding="utf-8"), run_id)
    if row is None:
        raise PublicationError("The saved run has no entry in docs/RUNS.md.")
    if csv.is_symlink() or archive.is_symlink() or any(path.is_symlink() for path in archive.rglob("*")):
        raise PublicationError("Saved run evidence must not contain symbolic links.")
    origin = git(repo, "remote", "get-url", "origin").stdout.strip()
    remote = git(repo, "ls-remote", "--symref", "origin", "HEAD").stdout
    branch = next((line.split()[1].removeprefix("refs/heads/") for line in remote.splitlines()
                   if line.startswith("ref: refs/heads/")), None)
    if not branch:
        raise PublicationError("The repository's default branch could not be determined.")
    author = {}
    for field in ("name", "email"):
        author[field] = git(repo, "config", "--get", "user." + field, check=False).stdout.strip()
        if not author[field]:
            raise PublicationError("Configure Git user.name and user.email before publishing a run.")
    website = repository_url(origin)
    paths = [f"results/{run_id}", f"results/{run_id}-results.csv"]
    with TemporaryDirectory(prefix="secret-filter-publish-") as temporary:
        checkout = Path(temporary)
        git(checkout, "init", "--quiet")
        git(checkout, "remote", "add", "origin", origin)
        for field, value in author.items():
            git(checkout, "config", "user." + field, value)
        for attempt in range(3):
            git(checkout, "fetch", "--quiet", "--no-tags", "--depth=1", "origin", "refs/heads/" + branch)
            base = git(checkout, "rev-parse", "FETCH_HEAD").stdout.strip()
            git(checkout, "update-ref", "HEAD", base)
            git(checkout, "read-tree", "FETCH_HEAD")
            saved_log = git(checkout, "show", "FETCH_HEAD:docs/RUNS.md", check=False)
            text = saved_log.stdout if saved_log.returncode == 0 else RUN_LOG_HEADER
            existing = log_row(text, run_id)
            if existing is not None and existing != row:
                raise PublicationError("GitHub already has a different log entry for this run. Nothing was overwritten.")
            if existing is None:
                lines = text.splitlines()
                table = [index for index, line in enumerate(lines) if line.startswith("|")]
                if len(table) < 2:
                    raise PublicationError("GitHub's docs/RUNS.md has no run table. Nothing was overwritten.")
                lines.insert(table[-1] + 1, row)
                text = "\n".join(lines) + "\n"
            (checkout / "docs").mkdir(exist_ok=True)
            (checkout / "docs" / "RUNS.md").write_text(text, encoding="utf-8")
            (checkout / "results").mkdir(exist_ok=True)
            shutil.copytree(archive, checkout / paths[0], dirs_exist_ok=True)
            shutil.copy2(csv, checkout / paths[1])
            git(checkout, "add", "--force", "--", "docs/RUNS.md", *paths)
            remote_files = git(checkout, "ls-tree", "-r", "--name-only", "FETCH_HEAD", "--", *paths).stdout
            artifact_diff = git(checkout, "diff", "--cached", "--quiet", "FETCH_HEAD", "--", *paths, check=False)
            if remote_files.strip() and artifact_diff.returncode:
                raise PublicationError("GitHub already has different evidence for this run. Nothing was overwritten.")
            if existing is not None and not remote_files.strip():
                raise PublicationError("GitHub already has a log entry without its evidence. Nothing was overwritten.")
            if existing is None:
                git(checkout, "commit", "--quiet", "-m", f"Record experiment run {run_id}")
                commit = git(checkout, "rev-parse", "HEAD").stdout.strip()
                pushed = git(checkout, "push", "origin", "HEAD:refs/heads/" + branch, check=False)
                if pushed.returncode:
                    head = git(checkout, "ls-remote", "origin", "refs/heads/" + branch).stdout.split()
                    if head and head[0] != base and attempt < 2:
                        continue
                    raise PublicationError("GitHub rejected the publish. Check write access and branch rules, then retry. Your saved evidence is preserved.")
            else:
                commit = base
            return {"published": True, "branch": branch, "commit": commit,
                    "url": website + "/blob/" + quote(branch, safe="") + "/docs/RUNS.md" if website else "",
                    "commit_url": website + "/commit/" + commit if website else ""}
    raise PublicationError("The repository changed repeatedly while publishing. Retry to publish your saved run.")
