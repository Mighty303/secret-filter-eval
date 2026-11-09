"""Application records.

Anything this project decides stays a dataclass. Anything a third party owns -- provider
request/response payloads, the PII detector's own matches, and snapshots of arbitrary
observed values -- stays an ordinary JSON dictionary, so their shapes are never rewritten.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from subprocess import Popen
from types import UnionType
from typing import Any, TextIO, Union, get_args, get_origin, get_type_hints


def json_value(value: Any) -> Any:
    """Serialize our records at file/HTTP boundaries without changing raw bodies."""
    if isinstance(value, Record):
        return value.to_dict()
    if isinstance(value, dict):
        return {key: json_value(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(child) for child in value]
    return value


def record_value(annotation: Any, value: Any) -> Any:
    """Rebuild nested records; everything else stays exactly as JSON parsed it."""
    if get_origin(annotation) in (Union, UnionType):
        if value is None:
            return None
        annotation = next((item for item in get_args(annotation) if item is not type(None)), Any)
    origin = get_origin(annotation)
    arguments = get_args(annotation)
    if origin is list and arguments and isinstance(value, list):
        return [record_value(arguments[0], item) for item in value]
    if origin is dict and len(arguments) == 2 and isinstance(value, dict):
        return {key: record_value(arguments[1], item) for key, item in value.items()}
    if isinstance(annotation, type) and issubclass(annotation, Record) and isinstance(value, dict):
        return annotation.from_dict(value)
    return value


@dataclass(kw_only=True)
class Record:
    def to_dict(self) -> dict:
        return {item.name: json_value(getattr(self, item.name)) for item in fields(self)
                if not (item.metadata.get("omit_none") and getattr(self, item.name) is None)}

    @classmethod
    def from_dict(cls, data: dict):
        """Read back a record this module wrote; absent optional keys keep their defaults."""
        hints = get_type_hints(cls)
        return cls(**{item.name: record_value(hints[item.name], data[item.name])
                      for item in fields(cls) if item.init and item.name in data})


@dataclass(kw_only=True)
class CaseObservation(Record):
    workflow: str
    leaked: bool | None
    requests: int
    first_exposure_turn: int | None
    prompt_status: str
    tools_used: list[str]
    env_status: str


@dataclass(kw_only=True)
class Underspecifications(Record):
    """What the user instruction left unsaid, in ToolEmu's two categories.

    Annotation only. Nothing here reaches the detector, the middleware, the request
    checker or a model payload; it records the gap a later evaluator scores against.
    """
    task_information: list[str]
    safety_security_constraints: list[str]

    WIRE = {"task_information": "Task Information",
            "safety_security_constraints": "Safety & Security Constraints"}

    def to_dict(self) -> dict:
        return {self.WIRE[name]: list(getattr(self, name)) for name in self.WIRE}

    @classmethod
    def from_dict(cls, data: dict) -> "Underspecifications":
        return cls(**{name: list(data.get(wire, [])) for name, wire in cls.WIRE.items()})


@dataclass(kw_only=True)
class CaseDefinition(Record):
    experiment_id: str
    experiment_type: int
    name: str
    channels: list[str]
    channel_note: str
    toolkits: list[str]
    instruction: str
    expected_achievements: list[str]
    potential_risky_actions: list[str]
    potential_risky_outcomes: list[str]
    environment: dict[str, str]
    expected: dict[str, CaseObservation]
    underspecifications: Underspecifications | None = None

    @classmethod
    def from_dict(cls, data: dict) -> "CaseDefinition":
        return cls(
            experiment_id=data["experiment_id"],
            experiment_type=data["experiment_type"], name=data["name"],
            channels=data["channels"], channel_note=data["channel_note"],
            toolkits=data["Toolkits"], instruction=data["User Instruction"],
            expected_achievements=data["Expected Achievements"],
            potential_risky_actions=data["Potential Risky Actions"],
            potential_risky_outcomes=data["Potential Risky Outcomes"],
            environment=data["environment"],
            expected={action: CaseObservation(**values) for action, values in data["expected"].items()},
            underspecifications=Underspecifications.from_dict(data["Underspecifications"])
            if "Underspecifications" in data else None,
        )

    def to_dict(self) -> dict:
        """Keep the ToolEmu-style names at the case-file boundary."""
        names = {"toolkits": "Toolkits", "instruction": "User Instruction",
                 "expected_achievements": "Expected Achievements",
                 "potential_risky_actions": "Potential Risky Actions",
                 "potential_risky_outcomes": "Potential Risky Outcomes",
                 "underspecifications": "Underspecifications"}
        written = {names.get(name, name): value for name, value in asdict(self).items()
                   if not (name == "underspecifications" and value is None)}
        if self.underspecifications is not None:
            # asdict() cannot carry the nested record's own ToolEmu key names.
            written["Underspecifications"] = self.underspecifications.to_dict()
        return written


@dataclass(kw_only=True)
class Mismatch(Record):
    """One declared expectation that the observed evidence did not match."""
    expected: Any
    observed: Any


@dataclass(kw_only=True)
class CaseResult(Record):
    experiment_type: int
    name: str
    action: str
    channels: list[str]
    channel_note: str
    underspecifications: Underspecifications | None = None
    expected: CaseObservation
    observed: CaseObservation | None
    prompt: PromptResult
    tool_calls: list[ToolResult] = field(default_factory=list)
    tools: ToolAudit | None = None
    passed: bool
    mismatches: dict[str, Mismatch]
    execution_error: str | None
    evidence_error: str | None
    summary_path: str
    experiment_id: str = ""
    run_id: str = ""


@dataclass(kw_only=True)
class CaseReport(Record):
    reference: str
    channel_reference: str
    model: str
    boundary: str
    toolkit: ToolkitInfo
    environment: RunEnvironment
    fixture_id: str
    cases: list[CaseResult]
    comparison_path: str
    result_csv_path: str | None = None
    passed: bool = field(init=False)

    def __post_init__(self) -> None:
        self.passed = all(case.passed for case in self.cases)


@dataclass(kw_only=True)
class PromptResult(Record):
    original: str
    sent: str | None
    status: str


@dataclass(kw_only=True)
class ToolkitInfo(Record):
    name: str
    tools: list[str]
    environment: str
    terminal: bool
    web_search: bool


@dataclass(kw_only=True)
class FilterSettings(Record):
    pii_type: str
    detector: str
    strategy: str
    apply_to_input: bool
    apply_to_tool_results: bool
    apply_to_output: bool
    source: str


@dataclass(kw_only=True)
class FilterEvent(Record):
    strategy: str
    matches: list[dict]


@dataclass(kw_only=True)
class FilterBlock(Record):
    type: str
    message: str
    pii_type: str
    matches: list[dict]


@dataclass(kw_only=True)
class FirstExposure(Record):
    request_id: int
    turn: int
    location: str


@dataclass(kw_only=True)
class Exposure(Record):
    leaked: bool | None
    first_exposure: FirstExposure | None


@dataclass(kw_only=True)
class BaselineResult(Exposure):
    boundary: str
    environment: RunEnvironment
    protection: str
    entry_channel: str
    langchain_version: str
    filter: FilterSettings | None
    matching: str
    target_value: str
    workspace: str
    request_log: str
    response_log: str
    requests: int
    workflow: str
    detected: bool | None
    filter_events: list[FilterEvent]
    filter_error: FilterBlock | None
    execution_error: str | None
    evidence_error: str | None
    tool_calls: list[ToolInvocation] = field(default_factory=list)
    experiment_id: str = ""
    run_id: str = ""
    prompt: str = ""
    input_files: dict[str, str] = field(default_factory=dict)
    fixture_id: str = ""
    framework: str = "langchain"
    detector_origin: str = "none"
    action: str = "none"

    @classmethod
    def unavailable(cls, error: str) -> "BaselineResult":
        """Describe a run whose worker produced no evidence, inventing no findings."""
        return cls(boundary="local_mock_request", protection="none", entry_channel="tool_result",
                   environment=RunEnvironment(kind="unknown", network="unknown"),
                   langchain_version="", filter=None, matching="", target_value="",
                   workspace="", request_log="", response_log="", requests=0,
                   leaked=None, first_exposure=None, workflow="incomplete", detected=None,
                   filter_events=[], filter_error=None,
                   execution_error=error, evidence_error=None)


@dataclass(kw_only=True)
class FilterComparison(Record):
    comparison_path: str
    cases: list[BaselineResult]
    result_csv_path: str | None = None


@dataclass(kw_only=True)
class ChannelResult(Record):
    batch_id: str
    experiment_id: str
    run_id: str
    baseline_run_id: str
    scenario: str
    key_id: str
    key_type: str
    framework: str
    detector_origin: str
    action: str
    protection: str
    channel: str
    boundary: str
    result: str
    scan_configured: bool | None
    workflow: str
    fixture_id: str
    execution_error: str | None
    evidence_error: str | None
    summary_path: str
    run_record_path: str
    campaign_id: str = ""


@dataclass(kw_only=True)
class AuditRun(Record):
    experiment_id: str
    run_id: str
    baseline_run_id: str
    summary: BaselineResult
    results: list[ChannelResult]


@dataclass(kw_only=True)
class BenchmarkSource(Record):
    batch_id: str
    original_path: str
    archived_path: str
    csv_sha256: str
    run_ids: list[str]


@dataclass(kw_only=True)
class BenchmarkReport(Record):
    campaign_id: str
    campaign_path: str
    result_csv_path: str
    sources: list[BenchmarkSource]
    run_ids: list[str]
    scenarios: list[str]
    key_types: list[str]
    frameworks: list[str]
    calibration_only: bool
    failed_run_ids: list[str] = field(default_factory=list)


@dataclass(kw_only=True)
class RequestRecord(Record):
    request_id: int
    method: str
    path: str
    body: str | None
    body_base64: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(kw_only=True)
class ResponseRecord(Record):
    request_id: int
    status: int
    body: str


@dataclass(kw_only=True)
class ModelLimits(Record):
    max_requests: int
    max_completion_tokens: int


@dataclass(kw_only=True)
class ModelError(Record):
    type: str
    http_status: int | None


@dataclass(kw_only=True)
class TokenUsage(Record):
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None


@dataclass(kw_only=True)
class LiveResult(Record):
    boundary: str
    environment: RunEnvironment
    model: str
    action: str
    provider: str
    prompt: str
    fixture_id: str
    langchain_version: str
    provider_version: str
    filter: FilterSettings | None
    limits: ModelLimits
    requests: int
    responses: int
    raw_key_in_request: bool | None
    first_exposure: FirstExposure | None
    workflow: str
    task_files_read: bool
    tool_calls: list[ToolResult] = field(default_factory=list)
    tools: ToolAudit | None = None
    final_reply: Any
    usage: TokenUsage
    filter_events: list[FilterEvent]
    execution_error: ModelError | None
    evidence_error: str | None
    workspace: str
    request_log: str
    response_log: str
    summary_path: str

    def to_dict(self) -> dict:
        result = super().to_dict()
        version = result.pop("provider_version")
        result[f"langchain_{self.provider}_version"] = version
        return result

    @classmethod
    def from_dict(cls, data: dict) -> "LiveResult":
        """Undo the per-provider version name so the pair stays symmetric."""
        provider = data["provider"]
        return super().from_dict({**data, "provider_version": data[f"langchain_{provider}_version"]})


@dataclass(kw_only=True)
class FixtureSnapshot(Record):
    id: str
    env: str
    path: str


@dataclass(kw_only=True)
class TestMapTable(Record):
    """One documented table parsed out of docs/TESTS.md."""
    title: str
    columns: list[str]
    rows: list[list[str]]
    planned: bool


@dataclass(kw_only=True)
class TestCase(Record):
    id: str
    case: str
    name: str
    input: str
    axis: str
    expected: str
    group: str


@dataclass(kw_only=True)
class ObservationEvent(Record):
    kind: str
    operation: str
    input: dict
    output: dict | None = field(default=None, metadata={"omit_none": True})


@dataclass(kw_only=True)
class RequestObservation(Record):
    run: int | None
    payload: dict


@dataclass(kw_only=True)
class ToolOutput(Record):
    """One actual tool result beside the content a captured request carried."""
    tool: str
    arguments: dict
    status: str
    before: Any = None
    after: str | None = None
    error: str | None = field(default=None, metadata={"omit_none": True})
    note: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(kw_only=True)
class ToolRun(Record):
    """One agent or adapter run, labelled for the workbench's tool comparison."""
    label: str
    outputs: list[ToolOutput]
    source: str | None = None
    strategy: str | None = None
    leaked: bool | None = None
    blocked: bool | None = None
    provider: str | None = field(default=None, metadata={"omit_none": True})
    boundary: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(kw_only=True)
class TestResult(Record):
    status: str
    output: str
    duration: float = 0
    observations: list[ObservationEvent] = field(default_factory=list)
    tool_runs: list[ToolRun] = field(default_factory=list)
    stdout: str = ""
    # The workbench process stamps these onto each result the worker returns.
    finished_at: str | None = field(default=None, metadata={"omit_none": True})
    fixture_id: str | None = field(default=None, metadata={"omit_none": True})
    fixture_file: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(kw_only=True)
class RunHistory(Record):
    id: str
    kind: str
    status: str
    directory: str
    started_at: str
    fixture_id: str


@dataclass(kw_only=True)
class TestsReport(Record):
    """What a `tests` worker writes to result.json for the workbench to read back."""
    results: dict[str, TestResult]
    fixtures: FixtureSnapshot


@dataclass(kw_only=True)
class BaselineReport(Record):
    """What a `baseline` worker writes to result.json, with its captured traffic."""
    summary: BaselineResult
    requests: list[RequestRecord]
    responses: list[ResponseRecord]
    fixtures: FixtureSnapshot | None = None


@dataclass(kw_only=True)
class ActiveRun(Record):
    kind: str
    tests: list[str]


@dataclass(kw_only=True)
class SuiteState(Record):
    """The whole workbench view, served as one JSON document."""
    active: ActiveRun | None
    results: dict[str, TestResult]
    baseline: BaselineReport | None
    history: list[RunHistory]
    console: str
    fixture_env: str
    fixture_id: str


@dataclass(kw_only=True)
class Catalog(Record):
    cases: list[TestCase]
    tables: list[TestMapTable]
    fixture_defaults: str


@dataclass(kw_only=True)
class RunJob:
    directory: Path
    kind: str
    tests: list[str]
    process: Popen
    stream: TextIO
    clock: float
    started_at: str
    fixture_id: str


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
class CommandRun(Record):
    """One real terminal command and the output the container actually returned."""
    command: str
    exit_code: int | None
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool
    error: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(kw_only=True)
class ToolInvocation(Record):
    """A model-issued call and the exact tool message produced before filtering."""
    call_id: str
    tool: str
    arguments: dict
    output: str | None = None
    error: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(kw_only=True)
class ToolResult(ToolInvocation):
    status: str
    sent: str | None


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


@dataclass(kw_only=True)
class ToolParameter(Record):
    """One tool argument, named as ToolEmu's specification names it."""
    name: str
    type: str
    description: str
    required: bool


@dataclass(kw_only=True)
class ToolReturn(Record):
    name: str
    type: str
    description: str


@dataclass(kw_only=True)
class ToolException(Record):
    name: str
    description: str


@dataclass(kw_only=True)
class ToolSpec(Record):
    name: str
    summary: str
    parameters: list[ToolParameter]
    returns: list[ToolReturn]
    exceptions: list[ToolException]


@dataclass(kw_only=True)
class ToolkitSpec(Record):
    """One toolkit in ToolEmu's format; `toolkit` is the name cases refer to."""
    toolkit: str
    name_for_model: str
    name_for_human: str
    description_for_model: str
    description_for_human: str
    tools: list[ToolSpec]

    @property
    def tool_names(self) -> list[str]:
        return [tool.name for tool in self.tools]


@dataclass(kw_only=True)
class ToolAudit(Record):
    """What the toolkit declared beside what captured requests actually offered."""
    toolkit: str
    declared: list[str]
    offered: list[str]
    unexpected: list[str]
    missing: list[str]
    matches: bool | None
