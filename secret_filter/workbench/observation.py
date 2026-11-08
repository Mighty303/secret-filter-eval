"""Record real calls, file reads, and assertions inside the disposable test worker."""

from contextlib import ExitStack
from dataclasses import asdict, is_dataclass
from functools import wraps
import inspect
import json
from pathlib import Path
import re
import sys
from threading import local
import time
from typing import cast
import unittest
from unittest.mock import patch

from secret_filter.harness.filters import API_KEY_PATTERN, REDACTION_PLACEHOLDER
from secret_filter.records import (FileRun, FileRunFile, ObservationEvent, ReadObservation,
                                   Record, RequestObservation, TestResult)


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
                        if item.operation == "run_experiment" and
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
        from secret_filter.harness.mock_server import MockServer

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
        # agent.create_tools builds the tool list for mocked and real runs alike, so
        # patching it there covers both. Skip a module that no longer imports the name.
        for name in ("secret_filter.harness.tools", "secret_filter.harness.agent",
                     "secret_filter.experiments.live"):
            module = sys.modules.get(name)
            factory = getattr(module, "create_file_tool", None)
            if factory is not None:
                stack.enter_context(patch.object(module, "create_file_tool",
                                                 self.observe_file_factory(factory)))
        for name in dir(unittest.TestCase):
            if name.startswith("assert"):
                method = getattr(unittest.TestCase, name)
                if callable(method):
                    stack.enter_context(patch.object(unittest.TestCase, name, self.wrap(method, assertion=True)))
        for module_name in ("secret_filter.harness.tools", "secret_filter.harness.agent",
                            "secret_filter.harness.evidence", "secret_filter.experiments.runner",
                            "secret_filter.experiments.comparison", "secret_filter.experiments.samples",
                            "secret_filter.experiments.live", "test_tools", "test_experiment",
                            "test_baseline", "test_filter", "test_live_model", "test_cases"):
            module = sys.modules.get(module_name)
            if module is not None:
                for name in ("read_file", "check_requests", "run_agent", "run_baseline",
                             "run_filter_comparison", "run_experiment", "run_live"):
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
