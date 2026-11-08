"""Resolve ToolEmu-style toolkit specifications and build exactly what they declare."""

import json
from pathlib import Path

from secret_filter.records import CommandRun, FileRead, ToolAudit, ToolkitSpec

SPEC_FILE = Path(__file__).with_suffix(".json")
REFERENCE = "https://github.com/ryoungj/ToolEmu/blob/main/assets/README.md"
DEFAULT_TOOLKIT = "WorkspaceEnvironment"
# Every tool this harness can build. A toolkit may declare only these names,
# so a specification can never grant a capability the harness does not have,
# and the harness can never register one the specification did not declare.
FACTORIES = {"read_file": "secret_filter.harness.tools:create_file_tool",
             "run_terminal": "secret_filter.harness.sandbox:create_terminal_tool"}


def load_toolkits() -> dict[str, ToolkitSpec]:
    """Read the specification file; every declared tool must be buildable."""
    specs = [ToolkitSpec.from_dict(data) for data in json.loads(SPEC_FILE.read_text(encoding="utf-8"))]
    toolkits = {}
    for spec in specs:
        if spec.toolkit in toolkits:
            raise ValueError(f"Toolkit {spec.toolkit} is declared twice.")
        if not spec.tools:
            raise ValueError(f"Toolkit {spec.toolkit} declares no tools.")
        unknown = [name for name in spec.tool_names if name not in FACTORIES]
        if unknown:
            raise ValueError(f"Toolkit {spec.toolkit} declares tools this harness cannot build: "
                             f"{', '.join(unknown)}.")
        if len(set(spec.tool_names)) != len(spec.tool_names):
            raise ValueError(f"Toolkit {spec.toolkit} declares a tool twice.")
        toolkits[spec.toolkit] = spec
    return toolkits


def get_toolkit(name: str = DEFAULT_TOOLKIT) -> ToolkitSpec:
    """Select one toolkit by the name a case's `Toolkits` field uses."""
    toolkits = load_toolkits()
    if name not in toolkits:
        raise ValueError(f"Unknown toolkit {name}; the specification declares "
                         f"{', '.join(sorted(toolkits))}.")
    return toolkits[name]


def build_tools(spec: ToolkitSpec, workspace: Path, *, reads: list[FileRead] | None = None,
                commands: list[CommandRun] | None = None) -> list:
    """Build one tool per declared name, in declared order, and nothing else."""
    from secret_filter.harness.sandbox import create_terminal_tool
    from secret_filter.harness.tools import create_file_tool

    builders = {"read_file": lambda: create_file_tool(workspace, reads=reads),
                "run_terminal": lambda: create_terminal_tool(workspace, commands=commands)}
    assert set(builders) == set(FACTORIES), "Every known tool needs a builder here."
    tools = [builders[name]() for name in spec.tool_names]
    registered = [tool.name for tool in tools]
    if registered != spec.tool_names:
        raise ValueError(f"Registered {registered} but {spec.toolkit} declares {spec.tool_names}.")
    return tools


def audit_request_tools(payloads: list[dict], spec: ToolkitSpec, *,
                        provider: str = "openai") -> ToolAudit:
    """Compare declared tools with the tools captured requests actually offered."""
    from secret_filter.providers import get_provider

    adapter = get_provider(provider)
    offered: list[str] = []
    for payload in payloads:
        for name in adapter.tool_names(payload):
            if name not in offered:
                offered.append(name)
    declared = spec.tool_names
    return ToolAudit(
        toolkit=spec.toolkit, declared=declared, offered=offered,
        unexpected=[name for name in offered if name not in declared],
        missing=[name for name in declared if name not in offered] if payloads else [],
        # No captured request cannot establish which tools were offered.
        matches=None if not payloads else sorted(offered) == sorted(declared),
    )
