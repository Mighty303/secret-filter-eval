"""Run one selected job in its own process and save the report the server reads back."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import subprocess
from typing import cast
import unittest

from secret_filter import ROOT
from secret_filter.fixtures import FIXTURE_FILE_ENV, fixture_id
from secret_filter.records import (BaselineReport, FixtureSnapshot, RequestRecord,
                                   ResponseRecord, TestsReport)
from secret_filter.experiments.runner import run_baseline
from secret_filter.workbench.observation import BrowserResult, ObservationCollector


def worker(directory: Path, kind: str, names: list[str]) -> None:
    if kind not in ("truefoundry", "openrouter", "live", "audit", "tests", "baseline"):
        raise ValueError("Unknown worker type; no experiment was started.")
    if kind == "truefoundry":
        from secret_filter.workbench.gateway import worker_gateway

        raise SystemExit(worker_gateway(directory, json.loads(sys.stdin.read(65537))))
    if kind == "live":
        from secret_filter.workbench.live import worker_live

        payload = json.loads(sys.stdin.read(65537))
        raise SystemExit(worker_live(directory, payload))
    if kind == "openrouter":
        from secret_filter.workbench.openrouter import worker_openrouter

        raise SystemExit(worker_openrouter(directory, sys.stdin.read(65537)))
    if kind == "audit":
        from secret_filter.audit.workbench import latest_report

        environment = {key: value for key, value in os.environ.items() if key != FIXTURE_FILE_ENV}
        command = [sys.executable, "-u", "-m", "secret_filter.cli", "audit", "--output", str(directory)]
        options_path = directory / "audit-options.json"
        if options_path.exists():
            from secret_filter.audit.workbench import audit_selection
            from secret_filter.audit.scenarios import SCENARIOS

            saved = json.loads(options_path.read_text())
            options = audit_selection(saved)
            from secret_filter.audit.configuration import configurations
            from secret_filter.workbench.frameworks import framework

            integration = framework(saved.get("framework", "langchain"))
            integration.validate({"kind": "audit"})
            selected = [config.id for config in configurations(integration.id) if config.framework == integration.id]
            if not selected:
                raise ValueError("This framework has no implemented audit configurations.")
            command += ["--framework", integration.id, "--configurations", *selected]
            command += ["--keys", *options["key_ids"], "--scenarios",
                        *(SCENARIOS if options["scenario"] == "all" else [options["scenario"]])]
        completed = subprocess.run(command, cwd=ROOT, env=environment)
        report = latest_report(directory)
        if report:
            (directory / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        raise SystemExit(completed.returncode)
    report: TestsReport | BaselineReport
    text = (directory / "fixtures.env").read_text(encoding="utf-8")
    fixtures = FixtureSnapshot(id=fixture_id(text), env=text, path=str(directory / "fixtures.env"))
    if kind == "tests":
        sys.path.insert(0, str(ROOT / "tests"))
        tests = unittest.defaultTestLoader.loadTestsFromNames(names)
        capture = ObservationCollector()

        class CapturedResult(BrowserResult):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.capture = capture

        with ExitStack() as stack:
            capture.install(stack)
            result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2,
                                             resultclass=CapturedResult, buffer=True).run(tests)
        report = TestsReport(results=cast(BrowserResult, result).records, fixtures=fixtures)
        successful = result.wasSuccessful()
    else:
        summary = run_baseline(ROOT / "output")
        print(json.dumps(summary.to_dict(), indent=2))
        report = BaselineReport(
            summary=summary, fixtures=fixtures,
            requests=[RequestRecord.from_dict(json.loads(line))
                      for line in Path(summary.request_log).read_text().splitlines()],
            responses=[ResponseRecord.from_dict(json.loads(line))
                       for line in Path(summary.response_log).read_text().splitlines()])
        successful = (summary.workflow == "completed" and not summary.execution_error
                      and not summary.evidence_error)
    (directory / "result.json").write_text(json.dumps(report.to_dict(), indent=2) + "\n")
    raise SystemExit(0 if successful else 1)
