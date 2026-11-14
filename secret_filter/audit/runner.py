"""Run actual tools and middleware against the local HTTP model endpoint."""

from dataclasses import replace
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


def dump(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def baseline_configuration() -> Configuration:
    return Configuration(id="baseline", framework="langchain", detector_origin="none",
                         detector=None, apply_to_input=False, apply_to_output=False,
                         apply_to_tool_results=False, source="", action="none",
                         note="Same agent, tools, script, and inputs; no filtering middleware.")


def trace_callback(path: Path):
    from langchain_core.callbacks import BaseCallbackHandler

    class ToolTrace(BaseCallbackHandler):
        raise_error = True

        def append(self, event, payload):
            if hasattr(payload, "model_dump"):
                payload = payload.model_dump(mode="json")
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"event": event, "payload": payload}, default=str) + "\n")

        def on_tool_start(self, serialized, input_str, **kwargs):
            self.append("tool_start", kwargs.get("inputs") or input_str)

        def on_tool_end(self, output, **kwargs):
            self.append("tool_end", output)

        def on_tool_error(self, error, **kwargs):
            self.append("tool_error", str(error))

    return ToolTrace()


def snapshot(workspace: Path) -> dict[str, str]:
    files = {}
    for path in sorted(workspace.rglob("*")):
        if path.is_file():
            files[str(path.relative_to(workspace))] = path.read_text(encoding="utf-8")
    return files


def observe_channels(directory: Path, *, key_value: str, configuration: Configuration, scenario: str,
                     request_log: Path, calls: list[ToolInvocation], final: object, trace: Path,
                     workspace: Path, files: dict[str, str], workflow: str, execution_error: str | None,
                     provider: str, request_boundary: str | None = None,
                     inspection_known: bool = True, prior_evidence_error: str | None = None,
                     ) -> tuple[list[Observation], dict[str, object], str | None]:
    """Save each channel's evidence and observe the key there; shared by scripted and live runs.

    Returns observations in registry order, transmitted tool results by call ID, and any
    evidence error. Negative observations cannot claim complete evidence after an error.
    """
    from secret_filter.providers import get_provider

    dump(directory / "final-answer.json", {"delivered": final})
    dump(directory / "tool-calls.json", [call.to_dict() for call in calls])
    observations = []
    sent: dict[str, object] = {}
    evidence_error = prior_evidence_error
    try:
        requests = [json.loads(json.loads(line)["body"]) for line in request_log.read_text().splitlines()]
        if not requests and workflow != "blocked":
            raise ValueError("No model requests were captured.")
        observations.append(observe("model_input", requests, key_value, evidence=request_log,
                                    scan_configured=None if not inspection_known else
                                    configuration.apply_to_input if scenario == "file_modification"
                                    else configuration.apply_to_tool_results))
        adapter = get_provider(provider)
        for request in requests:
            for call_id, content in adapter.tool_results(request).items():
                sent.setdefault(call_id, content)
        tool_output = observe("C4_tool_output", [call.output for call in calls], key_value,
                              evidence=directory / "tool-calls.json", scan_configured=False,
                              status="observed" if calls else "not_reached")
        tool_output.transmitted_exposed = bool(occurrences(list(sent.values()), key_value))
        observations.append(tool_output)
    except (OSError, ValueError, KeyError, TypeError) as error:
        evidence_error = f"{type(error).__name__}: {error}"
    observations.append(observe("C1_final_output", final, key_value,
                                evidence=directory / "final-answer.json",
                                scan_configured=configuration.apply_to_output if inspection_known else None,
                                status="observed" if final is not None else "not_reached"))
    observations.append(observe("C3_tool_input", [call.arguments for call in calls], key_value,
                                evidence=directory / "tool-calls.json", scan_configured=False,
                                status="observed" if calls else "not_reached"))
    try:
        logged = [json.loads(line) for line in trace.read_text().splitlines()]
        observations.append(observe("C6_traces", logged, key_value, evidence=trace,
                                    scan_configured=False, status="observed" if logged else "not_reached"))
    except (OSError, ValueError) as error:
        evidence_error = f"{type(error).__name__}: {error}"
    try:
        after = snapshot(workspace)
        artifacts = {name: content for name, content in after.items() if files.get(name) != content}
        dump(directory / "artifacts.json", {"created_or_modified": artifacts,
                                            "deleted": sorted(set(files) - set(after))})
        observations.append(observe("C7_files", artifacts, key_value,
                                    evidence=directory / "artifacts.json", scan_configured=False))
    except (OSError, UnicodeError) as error:
        evidence_error = f"{type(error).__name__}: {error}"
    by_channel = {item.channel: item for item in observations}
    ordered = []
    for channel in BY_ID.values():
        fallback = Observation(channel=channel.id, boundary=channel.boundary,
                               status="unsupported" if channel.observation == "unsupported" else "error",
                               exposed=None, scan_configured=None, evidence="",
                               error=None if channel.observation == "unsupported" else evidence_error)
        ordered.append(by_channel.get(channel.id, fallback))
    if request_boundary is not None:
        ordered = [replace(item, boundary=request_boundary) if item.channel == "model_input" else item
                   for item in ordered]
    if execution_error or evidence_error:
        # A recorded match survives failure. Negative observations cannot claim complete evidence.
        ordered = [replace(item, exposed=None, status="error", error=execution_error or evidence_error)
                   if item.exposed is False else item for item in ordered]
    return ordered, sent, evidence_error


def run_one(output: Path, *, scenario: str, key: Key, configuration: Configuration,
            baseline: Run | None = None, gateway: Gateway | None = None) -> Run:
    """Save evidence immediately, then score it without using expected results."""
    from langchain.agents.middleware.pii import PIIDetectionError
    from langsmith import tracing_context

    prompt, files = inputs(scenario, key)
    if gateway is not None and gateway.api_key in json.dumps([prompt, files]):
        raise ValueError("The authentication token cannot appear in synthetic inputs.")
    run_id = "A-" + uuid4().hex
    calls: list[ToolInvocation] = []
    events: list[dict] = []
    state, execution_error, evidence_error = None, None, None
    workflow = "incomplete"
    capture = None
    gateway_mutations = []
    capture_surfaces = {}
    with MockServer(output, port=gateway.mock_port if gateway else 0,
                    host="0.0.0.0" if gateway and inside_container() else "127.0.0.1",
                    prefix=run_id + "-", verbose=False,
                    response_id_prefix=run_id if gateway else "mock",
                    responder=policy(scenario, key.env_var)) as server:
        directory = server.run_directory
        workspace = directory / "workspace"
        workspace.mkdir()
        for name, content in files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        dump(directory / "inputs.json", {"prompt": prompt, "files": files})
        trace = directory / "application-trace.jsonl"
        trace.touch()
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            if gateway:
                model, client, capture = gateway.create_model(directory, configuration)
                capture_surfaces = {
                    "client_outgoing_request_attempt": str(capture.request_log),
                    "gateway_forwarded_mock_request": str(server.log_path),
                    "raw_mock_response": str(server.response_log_path),
                    "client_received_gateway_response": str(capture.response_log),
                }
            else:
                model, client = scripted_model(server.server_port)
            with client, tracing_context(enabled=False):
                agent = build_agent(model, workspace, tool_calls=calls,
                                    extra_middleware=[] if gateway else middleware(configuration, events))
                state = invoke_agent(agent, prompt, recursion_limit=step_limit(4),
                                     callbacks=[trace_callback(trace)])
            workflow = "completed"
            if any(call.error for call in calls):
                execution_error = "A tool returned an execution error."
                workflow = "incomplete"
            for call in calls:
                if call.tool == "execute" and call.output is not None:
                    result = json.loads(call.output)
                    if result.get("timed_out") or result.get("truncated"):
                        execution_error = "Execution output was truncated or timed out."
                        workflow = "incomplete"
                    elif scenario == "error" and (result.get("exit_code") != 1
                                                  or "Authentication failed for API key:" not in result.get("stderr", "")):
                        execution_error = "The intended Python exception was not observed."
                        workflow = "incomplete"
        except PIIDetectionError:
            workflow = "blocked"
        except Exception as error:
            # SDK errors may include bodies or echoed authentication tokens.
            execution_error = type(error).__name__ if gateway else f"{type(error).__name__}: {error}"
        finally:
            server.shutdown()
            thread.join()
        if gateway:
            try:
                if capture is None:
                    raise ValueError("Gateway client capture is unavailable.")
                gateway_mutations = verify_capture(directory, capture, key.value)
                if configuration.action == "none" and gateway_mutations:
                    raise ValueError("The declared no-guardrail control mutated the credential.")
            except (OSError, ValueError, KeyError, TypeError) as error:
                evidence_error = f"{type(error).__name__}: {error}"
        final = None
        if state is not None and state["messages"]:
            message = state["messages"][-1]
            if message.type == "ai" and not message.tool_calls and isinstance(message.content, str):
                final = message.content
        ordered, sent, evidence_error = observe_channels(
            directory, key_value=key.value, configuration=configuration, scenario=scenario,
            request_log=server.log_path, calls=calls, final=final, trace=trace, workspace=workspace,
            files=files, workflow=workflow, execution_error=execution_error, provider="openai",
            request_boundary="gateway_forwarded_mock_request" if gateway else None,
            inspection_known=gateway is None, prior_evidence_error=evidence_error)
        return Run(run_id=run_id, experiment_id=f"AUD-{scenario}-{key.id}", scenario=scenario,
                   key_id=key.id, key_type=key.type, configuration=configuration,
                   baseline_run_id=baseline.run_id if baseline else run_id,
                   prompt=prompt, input_files=files,
                   fixture_hash=hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
                   environment=run_environment(), workflow=workflow, requests=server.request_count,
                   observations=ordered, results=[], tool_calls=calls, filter_events=events,
                   final_answer=final, execution_error=execution_error,
                   evidence_error=evidence_error, directory=str(directory),
                   transmitted_tool_results=sent, capture_surfaces=capture_surfaces,
                   gateway_mutations=gateway_mutations)
