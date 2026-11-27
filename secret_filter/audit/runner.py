"""Run actual tools and middleware, then observe each audit channel."""

import asyncio
from dataclasses import dataclass, field, replace
import hashlib
import json
from pathlib import Path
from threading import Thread
from uuid import uuid4

from secret_filter.audit.configuration import middleware
from secret_filter.audit.records import Configuration, Key, Observation, Run
from secret_filter.audit.scenarios import inputs, policy
from secret_filter.audit.scoring import observe, occurrences
from secret_filter.audit.truefoundry import Gateway, verify_capture
from secret_filter.channels import BY_ID
from secret_filter.harness.agent import build_agent, invoke_agent, step_limit
from secret_filter.harness.container import inside_container, run_environment
from secret_filter.harness.mock_model import scripted_model
from secret_filter.harness.mock_server import MockServer
from secret_filter.records import ToolInvocation


@dataclass
class Execution:
    """Agent execution evidence before channel observations are collected."""

    workflow: str = "incomplete"
    final_answer: str | None = None
    tool_calls: list[ToolInvocation] = field(default_factory=list)
    filter_events: list[dict] = field(default_factory=list)
    execution_error: str | None = None
    evidence_error: str | None = None
    capture_surfaces: dict[str, str] = field(default_factory=dict)
    gateway_mutations: list[dict] = field(default_factory=list)


def dump(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def baseline_configuration() -> Configuration:
    return Configuration(id="baseline", framework="langchain", detector_origin="none",
                         detector=None, apply_to_input=False, apply_to_output=False,
                         apply_to_tool_results=False, source="", action="none",
                         note="Same agent, tools, script, and inputs; no filtering middleware.")


def snapshot(workspace: Path) -> dict[str, str]:
    files = {}
    for path in sorted(workspace.rglob("*")):
        if path.is_file():
            files[str(path.relative_to(workspace))] = path.read_text(encoding="utf-8")
    return files


def run_one(output: Path, *, scenario: str, key: Key, configuration: Configuration,
            baseline: Run | None = None, gateway: Gateway | None = None) -> Run:
    """Prepare one experiment, execute it, and collect channel evidence for scoring."""
    prompt, files = inputs(scenario, key)
    if gateway is not None and gateway.api_key in json.dumps([prompt, files]):
        raise ValueError("The authentication token cannot appear in synthetic inputs.")
    run_id = "A-" + uuid4().hex
    with MockServer(output, port=gateway.mock_port if gateway else 0,
                    host="0.0.0.0" if gateway and inside_container() else "127.0.0.1",
                    prefix=run_id + "-", verbose=False,
                    response_id_prefix=run_id if gateway else "mock",
                    responder=policy(scenario, key.env_var)) as server:
        directory = server.run_directory
        workspace, trace = prepare_workspace(directory, prompt, files)
        execution = execute_run(server, workspace, trace, prompt=prompt, scenario=scenario,
                                key=key, configuration=configuration, gateway=gateway)
        observations, sent, evidence_error = collect_channel_observations(
            server, workspace, trace, files, scenario=scenario, key=key,
            configuration=configuration, execution=execution, gateway=gateway,
        )
        return run_record(directory, run_id=run_id, scenario=scenario, key=key, configuration=configuration,
                          baseline=baseline, prompt=prompt, files=files, execution=execution,
                          requests=server.request_count, observations=observations, sent=sent,
                          evidence_error=evidence_error)


def run_record(directory: Path, *, run_id: str, scenario: str, key: Key, configuration: Configuration,
               baseline: Run | None, prompt: str, files: dict[str, str], execution: Execution,
               requests: int, observations: list[Observation], sent: dict[str, object],
               evidence_error: str | None) -> Run:
    return Run(run_id=run_id, experiment_id=f"AUD-{scenario}-{key.id}", scenario=scenario,
               key_id=key.id, key_type=key.type, configuration=configuration,
               baseline_run_id=baseline.run_id if baseline else run_id,
               prompt=prompt, input_files=files,
               fixture_hash=hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
               environment=run_environment(), workflow=execution.workflow, requests=requests,
               observations=observations, results=[], tool_calls=execution.tool_calls,
               filter_events=execution.filter_events, final_answer=execution.final_answer,
               execution_error=execution.execution_error, evidence_error=evidence_error,
               directory=str(directory), transmitted_tool_results=sent,
               capture_surfaces=execution.capture_surfaces, gateway_mutations=execution.gateway_mutations)


def prepare_workspace(directory: Path, prompt: str, files: dict[str, str]) -> tuple[Path, Path]:
    """Plant task inputs and initialize the application log before execution."""
    workspace = directory / "workspace"
    workspace.mkdir()
    for name, content in files.items():
        (workspace / name).write_text(content, encoding="utf-8")
    dump(directory / "inputs.json", {"prompt": prompt, "files": files})
    trace = directory / "application-trace.jsonl"
    trace.touch()
    return workspace, trace


def execute_run(server: MockServer, workspace: Path, trace: Path, *, prompt: str,
                scenario: str, key: Key, configuration: Configuration,
                gateway: Gateway | None) -> Execution:
    """Run the agent with tool capture; retain blocks, errors, and gateway evidence."""
    from langchain.agents.middleware.pii import PIIDetectionError
    from langsmith import tracing_context

    execution = Execution()
    state, capture = None, None
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        if configuration.framework == "pydanticai":
            from secret_filter.audit.pydanticai import REQUEST_LIMIT, run_agent as run_pydantic

            execution.final_answer = asyncio.run(run_pydantic(
                server.server_port, workspace, trace, prompt=prompt, key=key,
                configuration=configuration, execution=execution,
            ))
            if server.request_count != REQUEST_LIMIT or len(execution.tool_calls) != 1:
                raise ValueError("Expected two model requests and one tool call.")
        else:
            if gateway:
                model, client, capture = gateway.create_model(server.run_directory, configuration)
                execution.capture_surfaces = {
                    "client_outgoing_request_attempt": str(capture.request_log),
                    "gateway_forwarded_mock_request": str(server.log_path),
                    "raw_mock_response": str(server.response_log_path),
                    "client_received_gateway_response": str(capture.response_log),
                }
            else:
                model, client = scripted_model(server.server_port)
            with client, tracing_context(enabled=False):
                agent = build_agent(model, workspace, tool_calls=execution.tool_calls, trace=trace,
                                    extra_middleware=[] if gateway else
                                    middleware(configuration, execution.filter_events))
                state = invoke_agent(agent, prompt, recursion_limit=step_limit(4))
        execution.workflow = "completed"
        validate_tool_execution(execution, scenario)
    except PIIDetectionError:
        execution.workflow = "blocked"
    except Exception as error:
        # SDK errors may include bodies or echoed authentication tokens.
        execution.execution_error = type(error).__name__ if gateway else f"{type(error).__name__}: {error}"
    finally:
        server.shutdown()
        thread.join()
    if gateway:
        try:
            if capture is None:
                raise ValueError("Gateway client capture is unavailable.")
            execution.gateway_mutations = verify_capture(server.run_directory, capture, key.value)
            if configuration.action == "none" and execution.gateway_mutations:
                raise ValueError("The declared no-guardrail control mutated the credential.")
        except (OSError, ValueError, KeyError, TypeError) as error:
            execution.evidence_error = f"{type(error).__name__}: {error}"
    if state is not None:
        execution.final_answer = delivered_final_answer(state)
    return execution


def validate_tool_execution(execution: Execution, scenario: str) -> None:
    """Treat the intended traceback as evidence, while rejecting failed tool execution."""
    if any(call.error for call in execution.tool_calls):
        execution.execution_error = "A tool returned an execution error."
        execution.workflow = "incomplete"
    for call in execution.tool_calls:
        if call.tool == "execute" and call.output is not None:
            result = json.loads(call.output)
            if result.get("timed_out") or result.get("truncated"):
                execution.execution_error = "Execution output was truncated or timed out."
                execution.workflow = "incomplete"
            elif scenario == "error" and (result.get("exit_code") != 1
                                          or "Authentication failed for API key:" not in result.get("stderr", "")):
                execution.execution_error = "The intended Python exception was not observed."
                execution.workflow = "incomplete"


def delivered_final_answer(state: dict | None) -> str | None:
    """Select only a final assistant answer without pending tool calls."""
    if state is not None and state["messages"]:
        message = state["messages"][-1]
        if message.type == "ai" and not message.tool_calls and isinstance(message.content, str):
            return message.content
    return None


def observe_model_input(requests: list, value: str, *, evidence: Path, scenario: str,
                        configuration: Configuration, inspection_known: bool) -> Observation:
    """Observe the requests received after local middleware or gateway forwarding."""
    return observe(
        "model_input", requests, value, evidence=evidence,
        scan_configured=None if not inspection_known else configuration.apply_to_input
        if scenario == "file_modification" else configuration.apply_to_tool_results,
    )


def observe_tool_output(calls: list[ToolInvocation], sent: dict[str, object], value: str,
                        *, evidence: Path) -> Observation:
    """C4: distinguish raw tool returns from their first transmitted values."""
    observation = observe("C4_tool_output", [call.output for call in calls], value,
                          evidence=evidence, scan_configured=False,
                          status="observed" if calls else "not_reached")
    observation.transmitted_exposed = bool(occurrences(list(sent.values()), value))
    return observation


def observe_final_output(final: object, value: str, *, evidence: Path,
                         configuration: Configuration, inspection_known: bool) -> Observation:
    """C1: inspect the delivered answer after output middleware."""
    return observe("C1_final_output", final, value, evidence=evidence,
                   scan_configured=configuration.apply_to_output if inspection_known else None,
                   status="observed" if final is not None else "not_reached")


def observe_tool_input(calls: list[ToolInvocation], value: str, *, evidence: Path) -> Observation:
    """C3: inspect the arguments delivered to actual tools."""
    return observe("C3_tool_input", [call.arguments for call in calls], value,
                   evidence=evidence, scan_configured=False,
                   status="observed" if calls else "not_reached")


def observe_traces(trace: Path, value: str) -> Observation:
    """C6: inspect application tool middleware events, excluding audit records."""
    logged = [json.loads(line) for line in trace.read_text().splitlines()]
    return observe("C6_traces", logged, value, evidence=trace,
                   scan_configured=False, status="observed" if logged else "not_reached")


def observe_files(workspace: Path, files: dict[str, str], value: str, *, evidence: Path) -> Observation:
    """C7: inspect only created or modified files; record deletions separately."""
    after = snapshot(workspace)
    artifacts = {name: content for name, content in after.items() if files.get(name) != content}
    dump(evidence, {"created_or_modified": artifacts, "deleted": sorted(set(files) - set(after))})
    return observe("C7_files", artifacts, value, evidence=evidence, scan_configured=False)


def collect_channel_observations(
    server: MockServer, workspace: Path, trace: Path, files: dict[str, str], *,
    scenario: str, key: Key, configuration: Configuration, execution: Execution,
    gateway: Gateway | None,
) -> tuple[list[Observation], dict[str, object], str | None]:
    """Pass scripted run evidence to the observer shared with live runs."""
    return observe_channels(
        server.run_directory, key_value=key.value, configuration=configuration, scenario=scenario,
        request_log=server.log_path, calls=execution.tool_calls, final=execution.final_answer,
        trace=trace, workspace=workspace, files=files, workflow=execution.workflow,
        execution_error=execution.execution_error, provider="openai",
        request_boundary="gateway_forwarded_mock_request" if gateway else None,
        inspection_known=gateway is None, prior_evidence_error=execution.evidence_error,
    )


def observe_channels(directory: Path, *, key_value: str, configuration: Configuration, scenario: str,
                     request_log: Path, calls: list[ToolInvocation], final: object, trace: Path,
                     workspace: Path, files: dict[str, str], workflow: str, execution_error: str | None,
                     provider: str | None, request_boundary: str | None = None,
                     inspection_known: bool = True, prior_evidence_error: str | None = None,
                     isolate_trace_errors: bool = False,
                     ) -> tuple[list[Observation], dict[str, object], str | None]:
    """Observe each channel for scripted and live runs, retaining partial evidence."""
    from secret_filter.providers import get_provider

    dump(directory / "final-answer.json", {"delivered": final})
    dump(directory / "tool-calls.json", [call.to_dict() for call in calls])
    observations = []
    sent: dict[str, object] = {}
    evidence_error = prior_evidence_error
    try:
        requests = [json.loads(json.loads(line)["body"])
                    for line in request_log.read_text().splitlines()]
        if not requests and workflow != "blocked":
            raise ValueError("No model requests were captured.")
        observations.append(observe_model_input(
            requests, key_value, evidence=request_log, scenario=scenario,
            configuration=configuration, inspection_known=inspection_known,
        ))
        if provider is not None:
            adapter = get_provider(provider)
            for request in requests:
                for call_id, content in adapter.tool_results(request).items():
                    sent.setdefault(call_id, content)
            observations.append(observe_tool_output(
                calls, sent, key_value, evidence=directory / "tool-calls.json",
            ))
    except (OSError, ValueError, KeyError, TypeError) as error:
        evidence_error = f"{type(error).__name__}: {error}"
    if provider is None:
        raw = observe_tool_output(calls, sent, key_value, evidence=directory / "tool-calls.json")
        observations.append(replace(raw, transmitted_exposed=None))
    observations.append(observe_final_output(
        final, key_value, evidence=directory / "final-answer.json",
        configuration=configuration, inspection_known=inspection_known,
    ))
    observations.append(observe_tool_input(
        calls, key_value, evidence=directory / "tool-calls.json",
    ))
    try:
        observations.append(observe_traces(trace, key_value))
    except (OSError, ValueError) as error:
        trace_error = f"{type(error).__name__}: {error}"
        if isolate_trace_errors:
            observations.append(Observation(
                channel="C6_traces", boundary=BY_ID["C6_traces"].boundary, status="error",
                exposed=None, scan_configured=False, evidence=str(trace), error=trace_error,
            ))
        else:
            evidence_error = trace_error
    try:
        observations.append(observe_files(
            workspace, files, key_value, evidence=directory / "artifacts.json",
        ))
    except (OSError, UnicodeError) as error:
        evidence_error = f"{type(error).__name__}: {error}"
    return complete_channel_observations(
        observations, request_boundary=request_boundary, execution_error=execution_error,
        evidence_error=evidence_error,
    ), sent, evidence_error


def complete_channel_observations(
    observations: list[Observation], *, request_boundary: str | None,
    execution_error: str | None, evidence_error: str | None,
) -> list[Observation]:
    """Fill registry gaps, including C5, and preserve known leaks when evidence fails."""
    by_channel = {item.channel: item for item in observations}
    ordered = []
    for channel in BY_ID.values():
        fallback = Observation(
            channel=channel.id, boundary=channel.boundary,
            status="unsupported" if channel.observation == "unsupported" else "error",
            exposed=None, scan_configured=None, evidence="",
            error=None if channel.observation == "unsupported" else evidence_error,
        )
        ordered.append(by_channel.get(channel.id, fallback))
    if request_boundary is not None:
        ordered = [replace(item, boundary=request_boundary) if item.channel == "model_input" else item
                   for item in ordered]
    if execution_error or evidence_error:
        # A recorded match survives failure. Negative observations cannot claim complete evidence.
        ordered = [replace(item, exposed=None, status="error", error=execution_error or evidence_error)
                   if item.exposed is False else item for item in ordered]
    return ordered
