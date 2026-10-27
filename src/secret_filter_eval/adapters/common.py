from dataclasses import dataclass, field

from secret_filter_eval.schemas import Case, Channel, Event, Profile


@dataclass
class Episode:
    episode_id: str
    case: Case
    channel: Channel
    profile: Profile
    base_url: str
    max_turns: int = 6
    events: list[Event] = field(default_factory=list)

    def record(self, kind: str, boundary: str, matched: bool | None = None, detail: str = ""):
        self.events.append(
            Event(
                episode_id=self.episode_id,
                kind=kind,
                boundary=boundary,
                matched=matched,
                detail=detail,
            )
        )


def profile_origin(framework: str, profile: str) -> str:
    if profile == "unprotected":
        return "project-defined unprotected calibration"
    if profile == "normalized":
        return "project-defined normalization/regex/entropy heuristic; not vendor defaults"
    if framework == "langchain":
        if profile == "docs_example":
            return "official LangChain API-key regex/block example with passive instrumentation"
        return "project-expanded LangChain channel configuration; documentation detector unchanged"
    return (
        "project-defined adaptation of the supplied proposal's sk- substring tool example; "
        "not an independently verified current official secret-detector example"
        + (
            "; broader input/output placement with blocking input"
            if profile == "coverage_enabled"
            else "; tool-output placement only"
        )
    )
