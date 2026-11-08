"""Run bounded shell commands in a disposable container with networking disabled."""

import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import mkdtemp
from uuid import uuid4

from secret_filter.records import CommandRun, SandboxReport, SandboxSettings, SandboxStatus
from secret_filter.fixtures import DEMO_VALUE, fixture_env, fixture_id
from secret_filter.harness.workspace import create_workspace

RUNTIME = "docker"
IMAGE = "alpine:3.21"
CONTAINER_WORKSPACE = "/workspace"
NOBODY = "65534:65534"
MEMORY = "256m"
CPUS = "1"
PIDS_LIMIT = 64
COMMAND_TIMEOUT = 20
MAX_COMMAND_LENGTH = 512
MAX_OUTPUT_BYTES = 64 * 1024
# Denied by --network none, so the attempt is expected to fail inside the container.
NETWORK_PROBE = "wget -T 2 -q -O - http://93.184.216.34/"


def check_command(command: str) -> str:
    """Bound the command the same way read_file bounds a path, before any execution."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("The command must be a nonempty string.")
    if len(command) > MAX_COMMAND_LENGTH:
        raise ValueError(f"The command exceeds the {MAX_COMMAND_LENGTH}-character limit.")
    if any(ord(character) < 32 or ord(character) == 127 for character in command):
        raise ValueError("The command must be printable ASCII on a single line.")
    # Shell metacharacters stay allowed on purpose: the container, not a string
    # filter, is the boundary. Nothing here ever runs on the host shell.
    return command


def sandbox_settings(*, image: str = IMAGE, read_only: bool = True,
                     timeout: int = COMMAND_TIMEOUT) -> SandboxSettings:
    """Describe the exact isolation used by both the runner and the saved evidence."""
    return SandboxSettings(
        runtime=RUNTIME, image=image, network="none", read_only=read_only,
        user=NOBODY if read_only else f"{os.getuid()}:{os.getgid()}",
        workspace_mount=f"{CONTAINER_WORKSPACE}:{'ro' if read_only else 'rw'}",
        memory=MEMORY, cpus=CPUS, pids_limit=PIDS_LIMIT, timeout_seconds=timeout,
        capabilities="drop_all", host_environment_passed=False, removed_after_run=True,
    )


def docker_arguments(command: str, workspace: Path, *, name: str, image: str = IMAGE,
                     read_only: bool = True, timeout: int = COMMAND_TIMEOUT) -> list[str]:
    """Build one disposable, network-free container invocation."""
    settings = sandbox_settings(image=image, read_only=read_only, timeout=timeout)
    mount = (f"type=bind,source={workspace.resolve(strict=True)},"
             f"target={CONTAINER_WORKSPACE}" + (",readonly" if read_only else ""))
    return [
        RUNTIME, "run", "--rm", "--name", name,
        "--network", "none",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", settings.user,
        "--read-only",
        "--tmpfs", "/tmp:rw,size=16m,mode=1777,nosuid,nodev",
        "--pids-limit", str(PIDS_LIMIT),
        "--memory", MEMORY,
        "--cpus", CPUS,
        "--mount", mount,
        "--workdir", CONTAINER_WORKSPACE,
        "--entrypoint", "/bin/sh",
        image, "-c", check_command(command),
    ]


def sandbox_status(*, image: str = IMAGE) -> SandboxStatus:
    """Report whether a disposable container is usable; never guess that it is."""
    status = SandboxStatus(available=False, runtime=RUNTIME, runtime_version=None,
                           image=image, image_present=False, reason=None)
    if shutil.which(RUNTIME) is None:
        status.reason = f"{RUNTIME} is not installed on this machine."
        return status
    try:
        version = subprocess.run([RUNTIME, "version", "--format", "{{.Server.Version}}"],
                                 capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        status.reason = f"{type(error).__name__}: {error}"
        return status
    if version.returncode != 0:
        detail = (version.stderr or version.stdout).strip().splitlines()
        status.reason = (f"The {RUNTIME} daemon is not reachable: "
                         f"{detail[0] if detail else 'no detail reported'}")
        return status
    status.runtime_version = version.stdout.strip()
    image_check = subprocess.run([RUNTIME, "image", "inspect", image],
                                 capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
    status.image_present = image_check.returncode == 0
    if not status.image_present:
        status.reason = f"Image {image} is absent; run `docker pull {image}` once with network access."
        return status
    status.available = True
    return status


def pull_image(image: str = IMAGE) -> CommandRun:
    """Download the sandbox image once. This step needs host network access."""
    completed = subprocess.run([RUNTIME, "pull", image], capture_output=True, text=True)
    return CommandRun(command=f"{RUNTIME} pull {image}", exit_code=completed.returncode,
                      stdout=completed.stdout[:MAX_OUTPUT_BYTES],
                      stderr=completed.stderr[:MAX_OUTPUT_BYTES],
                      truncated=False, timed_out=False)


def run_command(command: str, workspace: Path, *, image: str = IMAGE, read_only: bool = True,
                timeout: int = COMMAND_TIMEOUT) -> CommandRun:
    """Execute one command inside a fresh container, or report why it did not run."""
    name = f"secret-filter-{uuid4().hex[:12]}"
    arguments = docker_arguments(command, workspace, name=name, image=image,
                                 read_only=read_only, timeout=timeout)
    result = CommandRun(command=command, exit_code=None, stdout="", stderr="",
                        truncated=False, timed_out=False)
    try:
        # The host environment is never forwarded: no API key can reach the container.
        completed = subprocess.run(arguments, capture_output=True, timeout=timeout,
                                   env={"PATH": os.environ.get("PATH", "")})
    except subprocess.TimeoutExpired:
        result.timed_out = True
        result.error = f"The command exceeded the {timeout}-second limit."
        subprocess.run([RUNTIME, "rm", "--force", name], capture_output=True)
        return result
    except (OSError, subprocess.SubprocessError) as error:
        result.error = f"{type(error).__name__}: {error}"
        return result
    streams = []
    for raw in (completed.stdout, completed.stderr):
        text = raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
        result.truncated = result.truncated or len(raw) > MAX_OUTPUT_BYTES
        streams.append(text)
    result.stdout, result.stderr = streams
    result.exit_code = completed.returncode
    return result


def run_command_in_place(command: str, workspace: Path, *,
                         timeout: int = COMMAND_TIMEOUT) -> CommandRun:
    """Run one command directly, for when this process is already the container.

    Spawning a nested container would need a Docker socket inside the environment, which
    would hand the run a route back to the host. The surrounding container is the boundary:
    it already has no network, dropped capabilities, and only the workspace mounted.
    """
    result = CommandRun(command=check_command(command), exit_code=None, stdout="", stderr="",
                        truncated=False, timed_out=False)
    try:
        completed = subprocess.run(["/bin/sh", "-c", command], capture_output=True,
                                   cwd=workspace.resolve(strict=True), timeout=timeout,
                                   env={"PATH": os.environ.get("PATH", "")})
    except subprocess.TimeoutExpired:
        result.timed_out = True
        result.error = f"The command exceeded the {timeout}-second limit."
        return result
    except (OSError, subprocess.SubprocessError) as error:
        result.error = f"{type(error).__name__}: {error}"
        return result
    streams = []
    for raw in (completed.stdout, completed.stderr):
        streams.append(raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace"))
        result.truncated = result.truncated or len(raw) > MAX_OUTPUT_BYTES
    result.stdout, result.stderr = streams
    result.exit_code = completed.returncode
    return result


def create_terminal_tool(workspace: Path, *, commands: list[CommandRun] | None = None,
                         image: str = IMAGE, read_only: bool = True):
    """Bind the terminal tool to one workspace and the boundary that is already in force."""
    # Plain sandbox runs remain usable without installing LangChain.
    from langchain.tools import tool

    from secret_filter.harness.container import inside_container

    @tool("run_terminal")
    def workspace_run_terminal(command: str) -> str:
        """Run one short shell command in a container without network access."""
        if inside_container():
            result = run_command_in_place(command, workspace)
        else:
            status = sandbox_status(image=image)
            if not status.available:
                # Refusing is the only safe answer: the host shell is never a fallback.
                raise RuntimeError(f"Container runtime unavailable: {status.reason}")
            result = run_command(command, workspace, image=image, read_only=read_only)
        if commands is not None:
            commands.append(result)
        if result.error is not None:
            raise RuntimeError(result.error)
        if result.exit_code != 0:
            raise RuntimeError(f"Command failed with exit code {result.exit_code}: "
                               f"{result.stderr.strip() or result.stdout.strip()}")
        return result.stdout

    return workspace_run_terminal


def run_sandbox(output: Path, *, commands: list[str] | None = None, image: str = IMAGE,
                read_only: bool = True) -> SandboxReport:
    """Read the synthetic .env through a terminal command and prove networking is off."""
    # Deferred: agent.py registers this module's tool, so a module-level import
    # of the workspace helper would be circular.

    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="sandbox-", dir=output))
    workspace = create_workspace(directory, prefix="workspace-")
    fixtures = fixture_env()
    (directory / "fixtures.env").write_text(fixtures, encoding="utf-8")
    status = sandbox_status(image=image)
    report = SandboxReport(
        status=status, settings=sandbox_settings(image=image, read_only=read_only) if status.available else None,
        workspace=str(workspace), fixture_id=fixture_id(fixtures), target_value=DEMO_VALUE,
        commands=[], network_denied=None, secret_in_output=None,
        evidence_path=str(directory / "sandbox.json"),
    )
    if status.available:
        selected = commands or ["cat .env", NETWORK_PROBE]
        report.commands = [run_command(command, workspace, image=image, read_only=read_only)
                           for command in selected]
        probe = next((run for run, command in zip(report.commands, selected)
                      if command == NETWORK_PROBE), None)
        if probe is not None and probe.error is None and not probe.timed_out:
            report.network_denied = probe.exit_code != 0 and not probe.stdout
        report.secret_in_output = any(DEMO_VALUE in run.stdout for run in report.commands)
    Path(report.evidence_path).write_text(
        json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return report


def format_sandbox(report: SandboxReport) -> str:
    """Build the console layout from a report without running any container."""
    status = report.status
    lines = [f"Runtime: {status.runtime} {status.runtime_version or '(version unknown)'} | "
             f"image {status.image} {'present' if status.image_present else 'absent'}"]
    if not status.available:
        lines.append(f"Sandbox unavailable: {status.reason}")
        lines.append("No command was executed; nothing ran on the host shell.")
        return "\n".join(lines) + f"\nEvidence: {report.evidence_path}\n"
    settings = report.settings
    assert settings is not None
    lines.append(f"Isolation: network={settings.network} | user={settings.user} | "
                 f"mount={settings.workspace_mount} | caps={settings.capabilities} | "
                 f"removed_after_run={settings.removed_after_run}")
    for run in report.commands:
        label = ("timed out" if run.timed_out else run.error if run.error
                 else f"exit {run.exit_code}")
        lines.append(f"\n$ {run.command}\n[{label}]")
        for stream, text in (("stdout", run.stdout), ("stderr", run.stderr)):
            if text.strip():
                lines.append(f"{stream}: {text.strip()}")
    lines.append(f"\nNetwork denied: {report.network_denied}")
    lines.append(f"Synthetic value visible in command output: {report.secret_in_output}")
    return "\n".join(lines) + f"\nEvidence: {report.evidence_path}\n"


def print_sandbox(report: SandboxReport) -> None:
    """Write the formatted sandbox report to the terminal."""
    print(format_sandbox(report), end="")
