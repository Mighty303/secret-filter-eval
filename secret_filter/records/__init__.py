"""Application records.

Anything this project decides stays a dataclass. Anything a third party owns -- provider
request/response payloads, the PII detector's own matches, and snapshots of arbitrary
observed values -- stays an ordinary JSON dictionary, so their shapes are never rewritten.

Every record is importable from this package, so which module a record lives in can change
without touching the code that reads it.
"""

from secret_filter.records.base import Record, json_value, record_value
from secret_filter.records.filters import FilterBlock, FilterEvent, FilterSettings
from secret_filter.records.http import RequestRecord, ResponseRecord
from secret_filter.records.tools import (
    CommandRun, ToolAudit, ToolException, ToolInvocation, ToolParameter, ToolResult, ToolReturn,
    ToolSpec, ToolkitInfo, ToolkitSpec,
)
from secret_filter.records.environment import (
    ContainerStatus, RunEnvironment, SandboxReport, SandboxSettings, SandboxStatus,
)
from secret_filter.records.audit import (
    AuditRun, BaselineResult, BenchmarkReport, BenchmarkSource, ChannelResult, Exposure,
    FilterComparison, FirstExposure,
)
from secret_filter.records.live import (
    FixtureSnapshot, LiveResult, ModelError, ModelLimits, TokenUsage,
)
from secret_filter.records.cases import (
    CaseDefinition, CaseObservation, CaseReport, CaseResult, Mismatch, PromptResult,
    Underspecifications,
)
from secret_filter.records.workbench import (
    ActiveRun, BaselineReport, Catalog, ObservationEvent, RequestObservation, RunHistory,
    RunJob, SuiteState, TestCase, TestMapTable, TestResult, TestsReport, ToolOutput, ToolRun,
)
