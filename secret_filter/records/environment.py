"""Where a run happened and what the sandbox allowed it to do."""

from __future__ import annotations

from dataclasses import dataclass, field

from secret_filter.records.base import Record
from secret_filter.records.tools import CommandRun


@dataclass(kw_only=True)
class SandboxStatus(Record):
    """Whether a disposable container is usable, and why not when it is not."""
    available: bool
    runtime: str
    runtime_version: str | None
    image: str
    image_present: bool
    reason: str | None



@dataclass(kw_only=True)
class ContainerStatus(SandboxStatus):
    """Whether the experiment environment itself can run. An absent image is buildable."""



@dataclass(kw_only=True)
class RunEnvironment(Record):
    """Where a run actually executed. Recorded as evidence, never assumed."""
    kind: str
    network: str
    runtime: str | None = field(default=None, metadata={"omit_none": True})
    runtime_version: str | None = field(default=None, metadata={"omit_none": True})
    image: str | None = field(default=None, metadata={"omit_none": True})

    def summary(self) -> str:
        if self.kind != "container":
            return f"host ({self.network} network)"
        return f"container {self.image} ({self.runtime} {self.runtime_version}, network {self.network})"



@dataclass(kw_only=True)
class SandboxSettings(Record):
    """The exact isolation applied to every terminal command."""
    runtime: str
    image: str
    network: str
    read_only: bool
    user: str
    workspace_mount: str
    memory: str
    cpus: str
    pids_limit: int
    timeout_seconds: int
    capabilities: str
    host_environment_passed: bool
    removed_after_run: bool



@dataclass(kw_only=True)
class SandboxReport(Record):
    status: SandboxStatus
    settings: SandboxSettings | None
    workspace: str
    fixture_id: str
    target_value: str
    commands: list[CommandRun]
    network_denied: bool | None
    secret_in_output: bool | None
    evidence_path: str
