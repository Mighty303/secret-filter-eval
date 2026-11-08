"""Application records; provider payloads remain ordinary JSON dictionaries."""

from dataclasses import asdict, dataclass, field


@dataclass(kw_only=True)
class CaseObservation:
    workflow: str
    leaked: bool | None
    requests: int
    first_exposure_turn: int | None
    files_read: list[str]
    env_status: str
    prompt_status: str


@dataclass(kw_only=True)
class CaseDefinition:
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

    @classmethod
    def from_dict(cls, data: dict) -> "CaseDefinition":
        return cls(
            experiment_type=data["experiment_type"], name=data["name"],
            channels=data["channels"], channel_note=data["channel_note"],
            toolkits=data["Toolkits"], instruction=data["User Instruction"],
            expected_achievements=data["Expected Achievements"],
            potential_risky_actions=data["Potential Risky Actions"],
            potential_risky_outcomes=data["Potential Risky Outcomes"],
            environment=data["environment"],
            expected={action: CaseObservation(**values) for action, values in data["expected"].items()},
        )

    def to_dict(self) -> dict:
        """Keep the ToolEmu-style names at the case-file boundary."""
        names = {"toolkits": "Toolkits", "instruction": "User Instruction",
                 "expected_achievements": "Expected Achievements",
                 "potential_risky_actions": "Potential Risky Actions",
                 "potential_risky_outcomes": "Potential Risky Outcomes"}
        return {names.get(name, name): value for name, value in asdict(self).items()}


@dataclass(kw_only=True)
class CaseResult:
    experiment_type: int
    name: str
    action: str
    channels: list[str]
    channel_note: str
    expected: CaseObservation
    observed: CaseObservation | None
    prompt: dict
    files: list[dict]
    passed: bool
    mismatches: dict
    execution_error: str | None
    evidence_error: str | None
    summary_path: str


@dataclass(kw_only=True)
class CaseReport:
    reference: str
    channel_reference: str
    model: str
    boundary: str
    toolkit: dict
    fixture_id: str
    cases: list[CaseResult]
    comparison_path: str
    passed: bool = field(init=False)

    def __post_init__(self) -> None:
        self.passed = all(case.passed for case in self.cases)
