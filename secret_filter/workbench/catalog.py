"""List the discovered unittest suite, grouped by test class."""

import re
import unittest

from secret_filter import ROOT
from secret_filter.records import TestCase

GROUPS = {"FileToolTests": "Workspace files", "MockServerTests": "HTTP boundary",
          "AgentTests": "Agent loop", "ExposureTests": "Exposure checker",
          "BaselineTests": "Baseline", "FilterTests": "LangChain filter", "SuiteTests": "Workbench",
          "LiveModelTests": "Live model (offline checks)", "SampleCaseTests": "Pilot calibration checks",
          "SandboxTests": "Container execution", "SandboxBoundaryTests": "Container execution",
          "LiveTerminalTests": "Container execution",
          "ToolkitSpecTests": "Toolkit specification",
          "LiveToolkitTests": "Toolkit specification", "WorkbenchTests": "Workbench",
          "WorkbenchDownloadTests": "Workbench",
          "DefaultCorpusTests": "Key format checks", "DefaultPipelineTests": "Key format checks",
          "LiveUIValidationTests": "Live agent UI (offline)", "LiveUITransportTests": "Live agent UI (offline)",
          "LiveUIServerTests": "Live agent UI (offline)",
          "AgentToolTests": "Read/write/execute integration", "ToolEvidenceTests": "Tool evidence",
          "AuditDefinitionTests": "Research experiment checks", "AuditPipelineTests": "Research experiment checks",
          "AuditContainerTests": "Research experiment checks",
          "TrueFoundryTests": "TrueFoundry (offline transport)",
          "TrueFoundryBrowserTests": "TrueFoundry UI (offline)",
          "FrameworkIsolationTests": "Framework isolation (offline)",
          "IsolationTests": "TrueFoundry installation isolation (offline)",
          "GatewayConnectionTests": "Gateway startup and connectivity (offline)",
          "ResultsTests": "CSV export checks", "BenchmarkTests": "Combined-results checks"}


def catalog() -> list[TestCase]:
    def flatten(suite):
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                yield from flatten(item)
            else:
                yield item

    cases = []
    for test in flatten(unittest.defaultTestLoader.discover(str(ROOT / "tests"))):
        match = re.match(r"([A-Z]\d{2}):\s*(.*)", test.shortDescription() or "")
        case_id = match[1] if match else ""
        name = test.id().split(".")[-1].removeprefix("test_").replace("_", " ").capitalize()
        cases.append(TestCase(id=test.id(), case=case_id, name=name,
                              input=test.shortDescription() or name,
                              axis="Suite behavior", expected="",
                              group=GROUPS.get(type(test).__name__, type(test).__name__)))
    return sorted(cases, key=lambda case: (case.group, case.case, case.id))
