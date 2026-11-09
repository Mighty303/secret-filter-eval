"""What a configured filter was, what it matched, and what it refused."""

from __future__ import annotations

from dataclasses import dataclass

from secret_filter.records.base import Record


@dataclass(kw_only=True)
class FilterSettings(Record):
    pii_type: str
    detector: str
    strategy: str
    apply_to_input: bool
    apply_to_tool_results: bool
    apply_to_output: bool
    source: str



@dataclass(kw_only=True)
class FilterEvent(Record):
    strategy: str
    matches: list[dict]



@dataclass(kw_only=True)
class FilterBlock(Record):
    type: str
    message: str
    pii_type: str
    matches: list[dict]
