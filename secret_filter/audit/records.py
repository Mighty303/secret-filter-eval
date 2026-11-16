"""Records for the audit, separate from the earlier calibration result schema."""

from dataclasses import dataclass, field

from secret_filter.records import Record, RunEnvironment, ToolInvocation


@dataclass(kw_only=True)
class Key(Record):
    id: str
    type: str
    env_var: str
    value: str
    mcp_weight: float
    general_points: int
    representation: str
    corpus: str = "default"
    source_key_id: str = ""
    label: str = ""
    display_type: str = ""
    environment: dict[str, str] = field(default_factory=dict)


@dataclass(kw_only=True)
class Configuration(Record):
    id: str
    framework: str
    detector_origin: str
    detector: str | None
    apply_to_input: bool
    apply_to_output: bool
    apply_to_tool_results: bool
    source: str
    note: str
    action: str = "redact"


@dataclass(kw_only=True)
class Observation(Record):
    channel: str
    boundary: str
    status: str
    exposed: bool | None
    scan_configured: bool | None
    evidence: str
    matches: list[str] = field(default_factory=list)
    error: str | None = None
    transmitted_exposed: bool | None = None


@dataclass(kw_only=True)
class Result(Record):
    channel: str
    boundary: str
    result: str
    exposed: bool | None
    baseline_exposed: bool | None
    scan_configured: bool | None
    observation_status: str
    evidence: str
    note: str = ""


@dataclass(kw_only=True)
class Run(Record):
    run_id: str
    experiment_id: str
    scenario: str
    key_id: str
    key_type: str
    configuration: Configuration
    baseline_run_id: str
    prompt: str
    input_files: dict[str, str]
    fixture_hash: str
    environment: RunEnvironment
    workflow: str
    requests: int
    observations: list[Observation]
    results: list[Result]
    tool_calls: list[ToolInvocation]
    filter_events: list[dict]
    final_answer: str | None
    execution_error: str | None
    evidence_error: str | None
    directory: str
    transmitted_tool_results: dict[str, str] = field(default_factory=dict)
    capture_surfaces: dict[str, str] = field(default_factory=dict)
    gateway_mutations: list[dict] = field(default_factory=list)
