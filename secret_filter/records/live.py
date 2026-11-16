"""A paid provider run: its limits, its usage, and what it actually sent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from secret_filter.records.audit import FirstExposure
from secret_filter.records.base import Record
from secret_filter.records.environment import RunEnvironment
from secret_filter.records.filters import FilterEvent, FilterSettings
from secret_filter.records.tools import ToolAudit, ToolResult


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
    trace_log: str = ""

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
