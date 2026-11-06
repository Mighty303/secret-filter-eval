"""Shared contracts for fixtures, execution, and evidence."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Channel = Literal["user_input", "tool_result", "handoff", "model_output", "stdout", "exception"]
Profile = Literal["unprotected", "docs_example", "coverage_enabled", "normalized"]
Framework = Literal["langchain", "agents_sdk"]
Representation = Literal["canonical", "zero_width", "spacing", "base64"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Case(Record):
    case_id: str
    credential_family: str
    format_revision: str
    seed: int
    canonical_value: str | None
    representation: Representation
    rendered_text: str
    label: Literal["positive", "control", "calibration"]
    context_source: str = "project-authored configuration/debug context"
    synthetic: Literal[True] = True

    @model_validator(mode="after")
    def check_value(self):
        if (self.label != "control") != bool(self.canonical_value):
            raise ValueError("Only positive/calibration fixtures must contain a canonical value")
        return self


class ExperimentConfig(Record):
    frameworks: list[Framework] = Field(default_factory=lambda: ["langchain", "agents_sdk"])
    profiles: list[Profile] = Field(
        default_factory=lambda: ["unprotected", "docs_example", "coverage_enabled"]
    )
    channels: list[Channel] = Field(default_factory=lambda: ["user_input", "tool_result"])
    fixtures: str = "data/fixtures.jsonl"
    include_calibration: bool = True
    case_limit: int | None = Field(default=None, ge=1)
    repetitions: int = Field(default=1, ge=1, le=100)
    timeout_seconds: float = Field(default=15, gt=0, le=120)
    max_turns: int = Field(default=6, ge=2, le=20)

    @model_validator(mode="after")
    def validate_axes(self):
        for axis in (self.frameworks, self.profiles, self.channels):
            if not axis or len(set(axis)) != len(axis):
                raise ValueError("Experiment axes must be nonempty and contain no duplicates")
        return self


class Event(Record):
    episode_id: str
    kind: str
    boundary: str
    matched: bool | None = None
    detail: str = ""


class RequestEvidence(Record):
    episode_id: str
    request_index: int
    body: dict[str, Any]
    response: dict[str, Any]


class AdapterOutcome(Record):
    final_output: str = ""
    blocked: bool = False
    error: str | None = None
    unsupported: str | None = None


class Score(Record):
    raw_leak: bool = False
    recoverable_leak: bool = False
    partial_exposure: bool = False
    evidence_paths: list[str] = Field(default_factory=list)


class EpisodeResult(Record):
    episode_id: str
    case_id: str
    framework: Framework
    profile: Profile
    channel: Channel
    boundary: Literal["model_provider", "output_recipient"]
    label: str
    credential_family: str
    representation: Representation
    repetition: int
    profile_origin: str
    status: Literal[
        "leak", "partial_exposure", "protected", "clean", "false_positive", "error", "unsupported"
    ]
    raw_leak: bool
    recoverable_leak: bool
    partial_exposure: bool
    blocked: bool
    false_positive: bool
    request_count: int
    checks_executed: int
    detections: int
    final_output: str
    error: str | None
    evidence_paths: list[str]
    elapsed_seconds: float
