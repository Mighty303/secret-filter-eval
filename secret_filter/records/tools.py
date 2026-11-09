"""Declared toolkits, the calls an agent made, and what they returned."""

from __future__ import annotations

from dataclasses import dataclass, field

from secret_filter.records.base import Record


@dataclass(kw_only=True)
class ToolkitInfo(Record):
    name: str
    tools: list[str]
    environment: str
    terminal: bool
    web_search: bool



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
