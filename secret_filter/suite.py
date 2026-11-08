"""A local browser workbench for the existing unittest suite and baseline."""

import argparse
from contextlib import ExitStack
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from functools import wraps
import inspect
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import subprocess
import sys
from tempfile import mkdtemp
from threading import Lock, local
import time
from typing import cast
import unittest
from unittest.mock import patch

from secret_filter.data import (ActiveRun, BaselineReport, BaselineResult, Catalog, FileRun, FileRunFile,
                                FixtureSnapshot, ObservationEvent, ReadObservation, Record,
                                RequestObservation, RequestRecord, ResponseRecord, RunHistory, RunJob,
                                SuiteState, TestCase, TestMapTable, TestResult, TestsReport, json_value)
from secret_filter.fixtures import FIXTURE_FILE_ENV, fixture_env, fixture_id, parse_fixture_env
from secret_filter.filters import API_KEY_PATTERN, REDACTION_PLACEHOLDER

ROOT = Path(__file__).resolve().parent.parent
GROUPS = {"FileToolTests": "File tool", "MockServerTests": "HTTP boundary",
          "AgentTests": "Agent loop", "ExposureTests": "Exposure checker",
          "BaselineTests": "Baseline", "FilterTests": "LangChain filter", "SuiteTests": "Workbench",
          "LiveModelTests": "Live model (offline checks)", "SampleCaseTests": "Sample experiments",
          "SandboxTests": "Container terminal", "SandboxBoundaryTests": "Container terminal"}


def test_map() -> list[TestMapTable]:
    tables = []
    heading = "Test map"
    rows = []
    for line in (ROOT / "docs/TESTS.md").read_text().splitlines() + [""]:
        if line.startswith("|"):
            rows.append([cell.strip().replace("`", "") for cell in line.strip("|").split("|")])
        else:
            if rows:
                tables.append(TestMapTable(
                    title=heading, columns=rows[0], rows=rows[2:],
                    planned=any(word in heading.lower() for word in ("future", "planned"))))
                rows = []
            if line.startswith("## "):
                heading = line[3:]
    return tables


def catalog() -> list[TestCase]:
    descriptions = {row[0]: row for table in test_map() for row in table.rows
                    if re.fullmatch(r"[A-Z]\d{2}", row[0])}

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
        row = descriptions.get(case_id)
        name = test.id().split(".")[-1].removeprefix("test_").replace("_", " ").capitalize()
        cases.append(TestCase(id=test.id(), case=case_id, name=row[2] if row else name,
                              input=row[2] if row else test.shortDescription() or name,
                              axis=row[1] if row else "Suite behavior", expected=row[3] if row else "",
                              group=GROUPS.get(type(test).__name__, type(test).__name__)))
    return sorted(cases, key=lambda case: (case.group, case.case, case.id))


def snapshot(value, depth=0):
    """Keep observed values JSON-safe, with explicit limits on large previews."""
    if depth > 12:
        return {"truncated": "Maximum nesting depth reached."}
    if isinstance(value, Record):
        return snapshot(value.to_dict(), depth)
    if is_dataclass(value) and not isinstance(value, type):
        return snapshot(asdict(value), depth)
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, str) and len(value) > 65536:
            return {"preview": value[:65536], "truncated": True, "length": len(value)}
        return value
    if isinstance(value, bytes):
        try:
            utf8 = value[:65536].decode("utf-8")
        except UnicodeDecodeError:
            utf8 = None
        return {"bytes_hex": value[:65536].hex(), "utf8": utf8,
                "length": len(value), "truncated": len(value) > 65536}
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, type):
        return value.__name__
    if isinstance(value, dict):
        return {str(key): snapshot(child, depth + 1) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [snapshot(child, depth + 1) for child in value]
    if hasattr(value, "model_dump"):
        return snapshot(value.model_dump(), depth + 1)
    return repr(value)[:2000]


class ObservationCollector:
    """Record real calls and assertions inside the disposable test worker."""
    def __init__(self):
        self.active: str | None = None
        self.events: dict[str | None, list[ObservationEvent]] = {}
        self.reads: dict[str | None, list[ReadObservation]] = {}
        self.requests: dict[str | None, list[RequestObservation]] = {}
        self.local = local()

    def agent_index(self, *, workspace=None, port=None):
        events = self.events.get(self.active, [])
        for index in range(len(events) - 1, -1, -1):
            event = events[index]
            if event.operation == "run_agent" and (
                (workspace is not None and event.input.get("workspace") == str(workspace)) or
                (port is not None and event.input.get("port") == port)
            ):
                return index
        return None

    def observe_file_factory(self, factory):
        @wraps(factory)
        def create(workspace, **kwargs):
            file_tool = factory(workspace, **kwargs)
            function = getattr(file_tool, "func")
            run = self.agent_index(workspace=workspace)

            @wraps(function)
            def read(*args, **kwargs):
                arguments = inspect.signature(function).bind(*args, **kwargs).arguments
                record = ReadObservation(run=run, file=arguments["path"])
                self.reads.setdefault(self.active, []).append(record)
                try:
                    value = function(*args, **kwargs)
                    record.before = snapshot(value)
                    return value
                except Exception as error:
                    record.error = f"{type(error).__name__}: {error}"
                    raise

            setattr(file_tool, "func", read)
            return file_tool
        return create

    def live_run(self, event: ObservationEvent) -> FileRun | None:
        """Summarize one offline adapter check from the result it actually returned."""
        summary = (event.output or {}).get("returned")
        if not isinstance(summary, dict):
            return None
        statuses = {"read_failed": "read_error", "not_sent": "not_observed"}
        provider = summary.get("provider", "openai")
        adapter = "Claude" if provider == "anthropic" else "GPT"
        return FileRun(
            label=f'{adapter} adapter (offline) · {summary["action"].capitalize()}',
            provider=provider, source="tool_result", strategy=summary["action"],
            boundary=summary["boundary"], leaked=summary["raw_key_in_request"],
            blocked=summary["workflow"] == "blocked",
            files=[FileRunFile(file=item["path"], before=item.get("content"), after=item.get("sent"),
                               error=item.get("error"), status=statuses.get(item["status"], item["status"]))
                   for item in summary["files"]],
        )

    def agent_label(self, arguments: dict, strategy: str, channel: str | None) -> str:
        """Name a run by where the filter sat, which action it took, and its channel."""
        placement = "Input + tool" if arguments.get("input_filter") and arguments.get("tool_filter") else (
            "Tool" if arguments.get("tool_filter") else "Input" if arguments.get("input_filter") else "No filter")
        label = placement + (" · " + strategy.capitalize() if placement != "No filter" else "")
        if channel is None:
            return label
        names = {"tool_result": "Tool result", "user_input": "User input", "clean_control": "Clean control"}
        return names.get(channel, channel) + " · " + label

    def sent_content(self, test_id: str | None, index: int, path: str) -> tuple[bool, str | None]:
        """Report whether a captured request carried this file, and what it carried."""
        for request in self.requests.get(test_id, []):
            if request.run != index:
                continue
            paths = {}
            for message in request.payload.get("messages", []):
                for call in message.get("tool_calls", []):
                    try:
                        paths[call["id"]] = json.loads(call["function"]["arguments"]).get("path")
                    except (KeyError, TypeError, ValueError):
                        continue
                if message.get("role") == "tool" and paths.get(message.get("tool_call_id")) == path:
                    return True, message.get("content")
        return False, None

    def agent_run(self, test_id: str | None, index: int, event: ObservationEvent,
                  events: list[ObservationEvent]) -> FileRun:
        """Compare this run's real tool returns with the request bodies the mock saved."""
        arguments = event.input
        summary = next(((item.output or {})["returned"] for item in events
                        if item.operation == "_run_case" and
                        (item.output or {}).get("returned", {}).get("workspace") == arguments["workspace"]), {})
        strategy = arguments.get("strategy", "block")
        channel = summary.get("entry_channel")
        error = (event.output or {}).get("raised") or {}
        files = []
        for read in self.reads.get(test_id, []):
            if read.run != index:
                continue
            entry = FileRunFile(file=read.file, before=read.before, error=read.error, status="not_observed")
            if read.error:
                entry.status = "read_error"
            elif summary.get("evidence_error"):
                entry.note = "Request evidence is unavailable."
            else:
                observed, entry.after = self.sent_content(test_id, index, read.file)
                if observed:
                    entry.status = "unchanged" if entry.after == read.before else (
                        "redacted" if strategy == "redact" and isinstance(read.before, str) and
                        re.sub(API_KEY_PATTERN, REDACTION_PLACEHOLDER, read.before) == entry.after else "changed")
                elif error.get("type") == "PIIDetectionError":
                    entry.status = "blocked"
            files.append(entry)
        return FileRun(label=self.agent_label(arguments, strategy, channel), source=channel,
                       strategy=strategy, leaked=summary.get("leaked"),
                       blocked=error.get("type") == "PIIDetectionError", files=files)

    def read_only_run(self, events: list[ObservationEvent]) -> FileRun | None:
        """Show plain file reads for checks that never start an agent."""
        files = []
        for event in events:
            if event.operation != "read_file":
                continue
            output = event.output or {}
            error = output.get("raised")
            files.append(FileRunFile(
                file=event.input["path"], before=output.get("returned"),
                status="read_error" if error else "read_only",
                error=f'{error["type"]}: {error["message"]}' if error else None))
        return FileRun(label="File read", files=files) if files else None

    def file_runs(self, test_id: str | None) -> list[FileRun]:
        """Compare tool returns with actual captured request messages, not final state."""
        events = self.events.get(test_id, [])
        runs = []
        for index, event in enumerate(events):
            if event.operation == "run_live":
                run = self.live_run(event)
                if run is not None:
                    runs.append(run)
            elif event.operation == "run_agent":
                runs.append(self.agent_run(test_id, index, event, events))
        if runs:
            return runs
        fallback = self.read_only_run(events)
        return [fallback] if fallback is not None else []

    def wrap(self, function, *, assertion=False):
        signature = inspect.signature(function)

        @wraps(function)
        def observed(*args, **kwargs):
            if self.active is None or (assertion and getattr(self.local, "asserting", False)):
                return function(*args, **kwargs)
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            values = dict(bound.arguments)
            values.pop("self", None)
            event = ObservationEvent(kind="assertion" if assertion else "call",
                                     operation=function.__qualname__, input=cast(dict, snapshot(values)))
            if function.__name__ == "check_requests":
                try:
                    event.input["saved_requests"] = snapshot(values["log_path"].read_text())
                except (OSError, UnicodeError) as error:
                    event.input["saved_requests"] = f"Unavailable: {type(error).__name__}"
            self.events.setdefault(self.active, []).append(event)
            previous = getattr(self.local, "asserting", False)
            if assertion:
                self.local.asserting = True
            try:
                value = function(*args, **kwargs)
                if assertion and hasattr(value, "__enter__"):
                    return ObservedContext(value, event)
                returned = value
                if function.__name__ == "request" and isinstance(value, tuple) and len(value) >= 2:
                    returned = {"status": value[0], "body": value[1]}
                    if len(value) > 2:
                        returned["headers"] = value[2]
                event.output = {"returned": snapshot(returned)}
                return value
            except Exception as error:
                event.output = {"raised": {"type": type(error).__name__, "message": str(error)}}
                raise
            finally:
                self.local.asserting = previous

        return observed

    def install(self, stack: ExitStack):
        from secret_filter.mock_server import MockServer

        original_capture = MockServer.capture

        @wraps(original_capture)
        def captured(server, method, path, body):
            request_id = original_capture(server, method, path, body)
            try:
                payload = json.loads(body)
                if self.active is not None and method == "POST" and path == "/v1/chat/completions" and isinstance(payload, dict):
                    self.requests.setdefault(self.active, []).append(RequestObservation(
                        run=self.agent_index(port=server.server_port), payload=payload))
            except (ValueError, UnicodeError):
                pass
            return request_id

        stack.enter_context(patch.object(MockServer, "capture", captured))
        for name in ("secret_filter.tools", "secret_filter.experiment"):
            module = sys.modules.get(name)
            if module is not None:
                stack.enter_context(patch.object(module, "create_file_tool", self.observe_file_factory(module.create_file_tool)))
        for name in dir(unittest.TestCase):
            if name.startswith("assert"):
                method = getattr(unittest.TestCase, name)
                if callable(method):
                    stack.enter_context(patch.object(unittest.TestCase, name, self.wrap(method, assertion=True)))
        for module_name in ("secret_filter.tools", "secret_filter.experiment", "test_tools",
                            "test_experiment", "test_baseline", "test_filter",
                            "secret_filter.live_model", "test_live_model", "secret_filter.cases", "test_cases"):
            module = sys.modules.get(module_name)
            if module is not None:
                for name in ("read_file", "check_requests", "run_agent", "run_baseline",
                             "run_filter_comparison", "_run_case", "run_live"):
                    function = getattr(module, name, None)
                    if function is not None:
                        stack.enter_context(patch.object(module, name, self.wrap(function)))
        for module_name, class_name in (("test_mock_server", "MockServerTests"), ("test_suite", "SuiteTests")):
            module = sys.modules.get(module_name)
            if module is not None:
                cls = getattr(module, class_name)
                stack.enter_context(patch.object(cls, "request", self.wrap(cls.request)))


class ObservedContext:
    def __init__(self, context, event):
        self.context = context
        self.event = event

    def __enter__(self):
        return self.context.__enter__()

    def __exit__(self, exception_type, exception, traceback):
        try:
            suppressed = self.context.__exit__(exception_type, exception, traceback)
            self.event.output = {"raised": None if exception is None else {
                "type": type(exception).__name__, "message": str(exception)},
                "matched_expected_exception": bool(suppressed)}
            return suppressed
        except Exception as error:
            self.event.output = {"assertion_failed": {"type": type(error).__name__, "message": str(error)}}
            raise


class BrowserResult(unittest.TextTestResult):
    capture: ObservationCollector | None = None
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records: dict[str, TestResult] = {}
        self.started = {}

    def startTest(self, test):
        self.started[test.id()] = time.perf_counter()
        if self.capture is not None:
            self.capture.active = test.id()
            self.capture.events[test.id()] = []
            self.capture.reads[test.id()] = []
            self.capture.requests[test.id()] = []
        super().startTest(test)

    def record(self, test, status, output=""):
        self.records[test.id()] = TestResult(status=status, output=output)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.record(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.record(test, "failed", self.failures[-1][1])

    def addError(self, test, err):
        super().addError(test, err)
        self.record(test, "error", self.errors[-1][1])

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            previous = self.records[test.id()].output if test.id() in self.records else ""
            error_type = err[0]
            failed = error_type is not None and issubclass(error_type, test.failureException)
            output = self.failures[-1][1] if failed else self.errors[-1][1]
            self.record(test, "failed" if failed else "error", previous + output)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.record(test, "skipped", reason)

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.record(test, "expected_failure", self.expectedFailures[-1][1])

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.record(test, "failed", "Unexpected success for a test marked as an expected failure.")

    def stopTest(self, test):
        record = self.records.setdefault(test.id(), TestResult(status="error", output="No result reported."))
        record.duration = round(time.perf_counter() - self.started[test.id()], 3)
        record.observations = self.capture.events.get(test.id(), []) if self.capture is not None else []
        record.file_runs = self.capture.file_runs(test.id()) if self.capture is not None else []
        record.stdout = "".join(buffer.getvalue() for name in ("_stdout_buffer", "_stderr_buffer")
                                   if (buffer := getattr(self, name, None)) is not None)
        if self.capture is not None:
            self.capture.active = None
        super().stopTest(test)


def worker(directory: Path, kind: str, names: list[str]) -> None:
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
        from secret_filter.experiment import run_baseline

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


class SuiteServer(ThreadingHTTPServer):
    def __init__(self, output: Path, port: int = 8100):
        self.fixture_path = output / "fixtures.env"
        text = self.fixture_path.read_text(encoding="utf-8") if self.fixture_path.exists() else fixture_env()
        self.fixture_text = fixture_env(parse_fixture_env(text))
        super().__init__(("127.0.0.1", port), SuiteHandler)
        self.output = output
        output.mkdir(parents=True, exist_ok=True)
        self.fixture_path.write_text(self.fixture_text, encoding="utf-8")
        self.cases = catalog()
        self.lock = Lock()
        self.active: RunJob | None = None
        self.results: dict[str, TestResult] = {}
        self.baseline: BaselineReport | None = None
        self.history: list[RunHistory] = []
        self.console = ""

    def refresh(self):
        if self.active is None:
            return
        job = self.active
        process = job.process
        if process.poll() is None:
            if time.monotonic() - job.clock < 120:
                return
            process.kill()
            process.wait()
        job.stream.close()
        self.console = (job.directory / "output.txt").read_text()
        result_path = job.directory / "result.json"
        try:
            report = json.loads(result_path.read_text()) if result_path.exists() else {}
        except ValueError:
            report = {}
        if job.kind == "tests":
            results = {name: TestResult.from_dict(data)
                       for name, data in (report.get("results") or {}).items()}
            for name in job.tests:
                results.setdefault(name, TestResult(status="runner_error", output=self.console))
            for result in results.values():
                result.finished_at = datetime.now(timezone.utc).isoformat()
                result.fixture_id = job.fixture_id
                result.fixture_file = str(job.directory / "fixtures.env")
            self.results.update(results)
        else:
            self.baseline = BaselineReport.from_dict(report) if report else BaselineReport(
                summary=BaselineResult.unavailable(self.console or "Runner failed."),
                requests=[], responses=[])
        self.history.insert(0, RunHistory(id=job.directory.name, kind=job.kind,
                                         status="passed" if process.returncode == 0 else "failed",
                                         directory=str(job.directory), started_at=job.started_at,
                                         fixture_id=job.fixture_id))
        self.history = self.history[:10]
        self.active = None

    def start(self, kind: str, names: list[str] | None = None):
        if kind not in ("tests", "baseline"):
            raise ValueError("Choose tests or baseline.")
        allowed = {case.id for case in self.cases}
        selected = sorted(allowed) if names is None else names
        if kind == "tests" and (not isinstance(selected, list) or not selected
                                or any(not isinstance(name, str) or name not in allowed for name in selected)):
            raise ValueError("Select discovered test IDs only.")
        with self.lock:
            self.refresh()
            if self.active is not None:
                raise RuntimeError("A run is already in progress.")
            self.output.mkdir(parents=True, exist_ok=True)
            directory = Path(mkdtemp(prefix="suite-", dir=self.output))
            fixture_path = directory / "fixtures.env"
            fixture_path.write_text(self.fixture_text, encoding="utf-8")
            command = [sys.executable, "-u", "-m", "secret_filter.suite", "--worker", str(directory), kind]
            if kind == "tests":
                command.extend(selected)
            stream = (directory / "output.txt").open("w")
            process = subprocess.Popen(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
                                       env={**os.environ, FIXTURE_FILE_ENV: str(fixture_path.resolve())})
            self.active = RunJob(directory=directory, kind=kind, tests=selected if kind == "tests" else [],
                                 process=process, stream=stream, clock=time.monotonic(),
                                 started_at=datetime.now(timezone.utc).isoformat(),
                                 fixture_id=fixture_id(self.fixture_text))

    def save_fixtures(self, text: str):
        canonical = fixture_env(parse_fixture_env(text))
        with self.lock:
            self.refresh()
            if self.active is not None:
                raise RuntimeError("Wait for the current run before applying fixtures.")
            if canonical != self.fixture_text:
                self.fixture_path.write_text(canonical, encoding="utf-8")
                self.fixture_text = canonical
                self.results = {}
                self.baseline = None
                self.console = ""

    def state(self) -> SuiteState:
        with self.lock:
            self.refresh()
            active = ActiveRun(kind=self.active.kind, tests=self.active.tests) if self.active else None
            return SuiteState(active=active, results=dict(self.results), baseline=self.baseline,
                              history=list(self.history), console=self.console,
                              fixture_env=self.fixture_text, fixture_id=fixture_id(self.fixture_text))

    def server_close(self):
        active = getattr(self, "active", None)
        if active:
            active.process.terminate()
            active.process.wait()
            active.stream.close()
        super().server_close()


class SuiteHandler(BaseHTTPRequestHandler):
    def respond(self, status, value, content_type="application/json"):
        body = json.dumps(json_value(value)).encode() if content_type == "application/json" else value
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        server = cast(SuiteServer, self.server)
        if self.headers.get("Host") != f"127.0.0.1:{server.server_port}":
            return self.respond(403, {"error": "Use the workbench's local address."})
        if self.path == "/":
            return self.respond(200, Path(__file__).with_suffix(".html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/catalog":
            return self.respond(200, Catalog(cases=server.cases, tables=test_map(),
                                             fixture_defaults=fixture_env()))
        if self.path == "/api/state":
            return self.respond(200, server.state())
        return self.respond(404, {"error": "Unknown route."})

    def do_POST(self):
        server = cast(SuiteServer, self.server)
        origin = f"http://127.0.0.1:{server.server_port}"
        if self.headers.get("Host") != origin.removeprefix("http://") or self.headers.get("Origin", origin) != origin:
            return self.respond(403, {"error": "Use the workbench's local address."})
        if self.path not in ("/api/run", "/api/fixtures"):
            return self.respond(404, {"error": "Unknown route."})
        if self.headers.get_content_type() != "application/json":
            return self.respond(415, {"error": "Send JSON."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError("Invalid request length.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Send a JSON object.")
            if self.path == "/api/fixtures":
                text = payload.get("env")
                if not isinstance(text, str):
                    raise ValueError("Fixture .env must be text.")
                server.save_fixtures(text)
                return self.respond(200, {"saved": True})
            kind = payload.get("kind")
            if not isinstance(kind, str):
                raise ValueError("Choose tests or baseline.")
            server.start(kind, payload.get("tests"))
        except (ValueError, TypeError) as error:
            return self.respond(400, {"error": str(error)})
        except RuntimeError as error:
            return self.respond(409, {"error": str(error)})
        return self.respond(202, {"started": True})

    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--worker", nargs="+", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(Path(args.worker[0]), args.worker[1], args.worker[2:])
        return
    with SuiteServer(ROOT / "output", port=args.port) as server:
        print(f"Test suite: http://127.0.0.1:{server.server_port}", flush=True)
        print("Stop with Ctrl+C.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
