"""What the browser workbench displays: the test map, runs, and suite state."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from subprocess import Popen
from typing import Any, TextIO

from secret_filter.records.audit import BaselineResult
from secret_filter.records.base import Record
from secret_filter.records.http import RequestRecord, ResponseRecord
from secret_filter.records.live import FixtureSnapshot


@dataclass(kw_only=True)
class TestMapTable(Record):
    """One documented table parsed out of docs/TESTS.md."""
    title: str
    columns: list[str]
    rows: list[list[str]]
    planned: bool



@dataclass(kw_only=True)
class TestCase(Record):
    id: str
    case: str
    name: str
    input: str
    axis: str
    expected: str
    group: str



@dataclass(kw_only=True)
class ObservationEvent(Record):
    kind: str
    operation: str
    input: dict
    output: dict | None = field(default=None, metadata={"omit_none": True})



@dataclass(kw_only=True)
class RequestObservation(Record):
    run: int | None
    payload: dict



@dataclass(kw_only=True)
class ToolOutput(Record):
    """One actual tool result beside the content a captured request carried."""
    tool: str
    arguments: dict
    status: str
    before: Any = None
    after: str | None = None
    error: str | None = field(default=None, metadata={"omit_none": True})
    note: str | None = field(default=None, metadata={"omit_none": True})



@dataclass(kw_only=True)
class ToolRun(Record):
    """One agent or adapter run, labelled for the workbench's tool comparison."""
    label: str
    outputs: list[ToolOutput]
    source: str | None = None
    strategy: str | None = None
    leaked: bool | None = None
    blocked: bool | None = None
    provider: str | None = field(default=None, metadata={"omit_none": True})
    boundary: str | None = field(default=None, metadata={"omit_none": True})



@dataclass(kw_only=True)
class TestResult(Record):
    status: str
    output: str
    duration: float = 0
    observations: list[ObservationEvent] = field(default_factory=list)
    tool_runs: list[ToolRun] = field(default_factory=list)
    stdout: str = ""
    # The workbench process stamps these onto each result the worker returns.
    finished_at: str | None = field(default=None, metadata={"omit_none": True})
    fixture_id: str | None = field(default=None, metadata={"omit_none": True})
    fixture_file: str | None = field(default=None, metadata={"omit_none": True})



@dataclass(kw_only=True)
class RunHistory(Record):
    id: str
    kind: str
    status: str
    directory: str
    started_at: str
    fixture_id: str



@dataclass(kw_only=True)
class TestsReport(Record):
    """What a `tests` worker writes to result.json for the workbench to read back."""
    results: dict[str, TestResult]
    fixtures: FixtureSnapshot



@dataclass(kw_only=True)
class BaselineReport(Record):
    """What a `baseline` worker writes to result.json, with its captured traffic."""
    summary: BaselineResult
    requests: list[RequestRecord]
    responses: list[ResponseRecord]
    fixtures: FixtureSnapshot | None = None



@dataclass(kw_only=True)
class ActiveRun(Record):
    kind: str
    tests: list[str]



@dataclass(kw_only=True)
class SuiteState(Record):
    """The whole workbench view, served as one JSON document."""
    active: ActiveRun | None
    results: dict[str, TestResult]
    baseline: BaselineReport | None
    history: list[RunHistory]
    console: str
    fixture_env: str
    fixture_id: str
    audit_csv_available: bool = False



@dataclass(kw_only=True)
class Catalog(Record):
    cases: list[TestCase]
    tables: list[TestMapTable]
    fixture_defaults: str



@dataclass(kw_only=True)
class RunJob:
    directory: Path
    kind: str
    tests: list[str]
    process: Popen
    stream: TextIO
    clock: float
    started_at: str
    fixture_id: str
