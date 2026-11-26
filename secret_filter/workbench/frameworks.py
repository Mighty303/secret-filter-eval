"""Registered integrations and the run types each framework can execute."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Framework:
    id: str
    label: str
    mode: str
    run_kind: str
    audit_kind: str
    engineering: bool = False

    @property
    def path(self) -> str:
        return f"/?framework={self.id}"

    def validate(self, payload: dict) -> dict:
        if payload.get("framework", self.id) != self.id:
            raise ValueError("The requested framework does not match this page.")
        allowed = {self.run_kind, self.audit_kind}
        if self.engineering:
            allowed.update(("tests", "baseline"))
        if payload.get("kind") not in allowed:
            raise ValueError(f"This run type is not supported by {self.label}.")
        return {**payload, "framework": self.id}


# Register an integration only after its worker and configuration are implemented.
# UI navigation, API validation, and isolated sessions all use these entries.
FRAMEWORK_REGISTRY = {
    "langchain": Framework("langchain", "LangChain", "live", "live", "audit", engineering=True),
    "pydanticai": Framework("pydanticai", "PydanticAI", "audit", "audit", "audit"),
    "truefoundry": Framework("truefoundry", "TrueFoundry", "gateway", "truefoundry", "truefoundry"),
    "openrouter": Framework("openrouter", "OpenRouter", "audit", "openrouter", "openrouter"),
}


def framework(value: str) -> Framework:
    if not isinstance(value, str):
        raise ValueError("Choose a registered framework.")
    try:
        return FRAMEWORK_REGISTRY[value]
    except KeyError:
        raise ValueError("Choose a registered framework.") from None
