"""One scored run, its paired control, and the campaign tables built from them."""

from __future__ import annotations

from dataclasses import dataclass, field

from secret_filter.records.base import Record
from secret_filter.records.environment import RunEnvironment
from secret_filter.records.filters import FilterBlock, FilterEvent, FilterSettings
from secret_filter.records.tools import ToolInvocation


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
    capture_surfaces: dict[str, str] = field(default_factory=dict)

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
    evidence_source: str = ""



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
