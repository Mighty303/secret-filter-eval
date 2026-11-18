"""Run a whole experiment inside a disposable container, so every sample shares one setting.

The container is the environment, not a treatment: samples differ by channel and filter
action, never by where they ran. Repeatable runs get `--network none`, which leaves the
container a working loopback and no route off the machine -- the mock endpoint and the agent
talk to each other inside, and no request can leave even by mistake.

Live and TrueFoundry runs are exceptions. They reach an external endpoint and get ordinary
egress. Nothing at the network layer narrows that to one host: provider addresses are
CDN-backed and move. The restriction that does hold is the one in RequestCapture.request(),
which refuses any URL other than the selected adapter's fixed endpoint, and it holds whether
the run is containerized or not.
TrueFoundry also publishes its observable mock on a host loopback port for a configured tunnel.
"""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess

from secret_filter import ROOT
from secret_filter.records import ContainerStatus, RunEnvironment

RUNTIME = "docker"
DOCKERFILE = ROOT / "Dockerfile"
IMAGE_REPOSITORY = "secret-filter-harness"
BUILD_TIMEOUT = 900
STATUS_TIMEOUT = 20
# Set inside the container so the CLI there runs the experiment instead of nesting another.
IN_CONTAINER_ENV = "SECRET_FILTER_IN_CONTAINER"
# Stamped on the way in so the run can record its own environment as evidence.
IMAGE_ENV = "SECRET_FILTER_ENVIRONMENT_IMAGE"
NETWORK_ENV = "SECRET_FILTER_ENVIRONMENT_NETWORK"
RUNTIME_ENV = "SECRET_FILTER_ENVIRONMENT_RUNTIME"
# Set by the managed launcher; only TrueFoundry workers join this tunnel's network.
GATEWAY_CONTAINER_ENV = "SECRET_FILTER_GATEWAY_CONTAINER"


def inside_container() -> bool:
    """Report whether this process is already the containerized run."""
    return os.environ.get(IN_CONTAINER_ENV) == "1"


def run_environment() -> RunEnvironment:
    """Describe where this process is running, from what the launcher stamped on it."""
    if not inside_container():
        return RunEnvironment(kind="host", network="host_default")
    runtime, _, version = os.environ.get(RUNTIME_ENV, "").partition(" ")
    return RunEnvironment(kind="container", network=os.environ.get(NETWORK_ENV, "unknown"),
                          runtime=runtime or None, runtime_version=version or None,
                          image=os.environ.get(IMAGE_ENV) or None)


def image_tag() -> str:
    """Tag the image by its inputs, so a changed lockfile cannot reuse a stale image."""
    digest = hashlib.sha256()
    for path in (ROOT / "pyproject.toml", ROOT / "uv.lock", DOCKERFILE):
        digest.update(path.read_bytes())
    return f"{IMAGE_REPOSITORY}:{digest.hexdigest()[:12]}"


def container_status(*, image: str | None = None) -> ContainerStatus:
    """Report whether a containerized run is possible; never guess that it is."""
    tag = image or image_tag()
    status = ContainerStatus(available=False, runtime=RUNTIME, runtime_version=None,
                             image=tag, image_present=False, reason=None)
    if shutil.which(RUNTIME) is None:
        status.reason = f"{RUNTIME} is not installed on this machine."
        return status
    try:
        version = subprocess.run([RUNTIME, "version", "--format", "{{.Server.Version}}"],
                                 capture_output=True, text=True, timeout=STATUS_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        status.reason = f"{type(error).__name__}: {error}"
        return status
    if version.returncode != 0:
        detail = (version.stderr or version.stdout).strip().splitlines()
        status.reason = (f"The {RUNTIME} daemon is not reachable: "
                         f"{detail[0] if detail else 'no detail reported'}")
        return status
    status.runtime_version = version.stdout.strip()
    present = subprocess.run([RUNTIME, "image", "inspect", tag],
                             capture_output=True, text=True, timeout=STATUS_TIMEOUT)
    status.image_present = present.returncode == 0
    status.available = True
    if not status.image_present:
        status.reason = f"Image {tag} is absent; it will be built on first use."
    return status


def build_image(*, image: str | None = None, quiet: bool = False) -> subprocess.CompletedProcess:
    """Build the environment image. Cached by tag, so this is a no-op once per lockfile."""
    tag = image or image_tag()
    arguments = [RUNTIME, "build", "-f", str(DOCKERFILE), "-t", tag, str(ROOT)]
    if quiet:
        arguments.append("--quiet")
    return subprocess.run(arguments, timeout=BUILD_TIMEOUT)


def docker_arguments(command: list[str], *, image: str, egress: bool, output: Path,
                     environment: dict[str, str], runtime_version: str | None = None,
                     mock_port: int | None = None, gateway_container: str | None = None) -> list[str]:
    """Build one disposable container invocation around the harness CLI."""
    if gateway_container and (not egress or mock_port is None):
        raise ValueError("A shared gateway network requires a TrueFoundry mock port and egress.")
    network = f"container:{gateway_container}" if gateway_container else "bridge" if egress else "none"
    arguments = [
        RUNTIME, "run", "--rm", "--init",
        "--network", network,
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        # Files written to the mounted output directory stay owned by the host user.
        "--user", f"{os.getuid()}:{os.getgid()}",
        # Mounted at the host's own absolute paths, so every path the run records --
        # workspace, request log, summary -- resolves identically inside and outside.
        "--mount", f"type=bind,source={ROOT / 'secret_filter'},"
                   f"target={ROOT / 'secret_filter'},readonly",
        "--mount", f"type=bind,source={output},target={output}",
        "--workdir", str(ROOT),
        "--env", f"{IN_CONTAINER_ENV}=1",
        # HOME is unset for an arbitrary uid; some libraries probe it on import.
        "--env", f"HOME={output}",
        "--env", f"{IMAGE_ENV}={image}",
        "--env", f"{NETWORK_ENV}={network}",
        "--env", f"{RUNTIME_ENV}={RUNTIME} {runtime_version or ''}".rstrip(),
    ]
    if mock_port is not None:
        if not egress or not 1 <= mock_port <= 65535:
            raise ValueError("Publishing a mock port requires gateway egress and a valid port.")
        if not gateway_container:
            arguments.extend(["--publish", f"127.0.0.1:{mock_port}:{mock_port}"])
    for name, value in environment.items():
        arguments.extend(["--env", f"{name}={value}"])
    arguments.append(image)
    return arguments + ["python", "-m", "secret_filter.cli", *command]


def run_in_container(command: list[str], *, egress: bool = False, output: Path | None = None,
                     environment: dict[str, str] | None = None,
                     image: str | None = None, input_text: str | None = None,
                     mock_port: int | None = None, gateway_container: str | None = None) -> int:
    """Re-run one CLI command inside the environment; returns its exit status."""
    tag = image or image_tag()
    status = container_status(image=tag)
    if not status.available:
        raise RuntimeError(f"Container runtime unavailable: {status.reason}")
    if not status.image_present:
        print(f"Building the experiment environment ({tag}); this happens once.", flush=True)
        built = build_image(image=tag)
        if built.returncode != 0:
            raise RuntimeError(f"Building {tag} failed with exit code {built.returncode}.")
    directory = (output or (ROOT / "output"))
    directory.mkdir(parents=True, exist_ok=True)
    connection = gateway_container or (os.environ.get(GATEWAY_CONTAINER_ENV) if mock_port is not None else None)
    if connection:
        if not gateway_container and str(mock_port) != os.environ.get("TRUEFOUNDRY_MOCK_PORT", str(mock_port)):
            raise RuntimeError("The mock port differs from the managed tunnel. Restart the launcher with the desired --mock-port.")
        running = subprocess.run([RUNTIME, "inspect", "--format", "{{.State.Running}}", connection],
                                 capture_output=True, text=True, timeout=STATUS_TIMEOUT)
        if running.returncode or running.stdout.strip() != "true":
            raise RuntimeError("The managed TrueFoundry connection stopped. Restart scripts/start-workbench.py --truefoundry --configure-routes.")
    arguments = docker_arguments(command, image=tag, egress=egress, output=directory,
                                 environment=environment or {},
                                 runtime_version=status.runtime_version, mock_port=mock_port,
                                 gateway_container=connection)
    if input_text is not None:
        arguments[2:2] = ["--interactive", "--sig-proxy=true"]
        return subprocess.run(arguments, input=input_text, text=True).returncode
    return subprocess.run(arguments).returncode
