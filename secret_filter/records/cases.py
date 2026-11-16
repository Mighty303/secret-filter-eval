"""ToolEmu-style case definitions and the observations scored against them."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from secret_filter.records.base import Record
from secret_filter.records.environment import RunEnvironment
from secret_filter.records.tools import ToolAudit, ToolResult, ToolkitInfo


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
