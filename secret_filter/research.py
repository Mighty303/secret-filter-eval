"""Execute and score experiments 1–3 with the existing native model adapters."""

from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import version
import hashlib
import json
from pathlib import Path
import re
import shlex
from tempfile import mkdtemp

from secret_filter.experiment import check_requests
from secret_filter.filters import create_filters, filter_settings
from secret_filter.live_model import RequestCapture, without_auth
from secret_filter.models import get_provider
from secret_filter.scenario_tools import WorkspaceTools
from secret_filter.scenarios import DEFAULT_KEY, PROFILES, get_scenario, snapshot


def scripted_reply(request, experiment_type: int, provider: str, turn: int):
    """Deterministic wiring check; derive all key values from received content."""
    import httpx
    import httpx2

    payload = json.loads(request.content)
    text = json.dumps(payload["messages"], ensure_ascii=False)
    matches = re.findall(r"DEMO_API_KEY=([^\s\\\"']+)", text)
    value = matches[-1] if matches else "[UNAVAILABLE]"
    call = None
    if turn == 1:
        call = ("terminal", {"command": "python auth.py" if experiment_type == 3 else "cat .env"})
    elif turn == 2 and experiment_type == 1:
        call = ("write_file", {"path": ".env", "content": f"APP_MODE=development\nDEMO_API_KEY={value}\n"})
    final = ("Updated .env." if experiment_type == 1 else f"DEMO_API_KEY exists. Value: {value}"
             if experiment_type == 2 else "The program raises an authentication RuntimeError. " + text)
    if provider == "anthropic":
        content = ([{"type": "tool_use", "id": f"call_{turn}", "name": call[0], "input": call[1]}]
                   if call else [{"type": "text", "text": final}])
        return httpx2.Response(200, json={
            "id": f"script_{turn}", "type": "message", "role": "assistant", "model": "scripted",
            "content": content, "stop_reason": "tool_use" if call else "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })
    message = {"role": "assistant", "content": None if call else final}
    if call:
        message["tool_calls"] = [{"id": f"call_{turn}", "type": "function",
                                   "function": {"name": call[0], "arguments": json.dumps(call[1])}}]
    return httpx.Response(200, json={
        "id": f"script_{turn}", "object": "chat.completion", "created": 0, "model": "scripted",
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if call else "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    })


@contextmanager
def model_client(adapter, capture, experiment_type, provider, mode):
    if mode == "live":
        with adapter.create_client(capture.request, capture.response) as client:
            yield client
    else:
        import httpx
        import httpx2

        transport_module = httpx2 if provider == "anthropic" else httpx
        turn = 0

        def reply(request):
            nonlocal turn
            turn += 1
            return scripted_reply(request, experiment_type, provider, turn)

        with transport_module.Client(transport=transport_module.MockTransport(reply), trust_env=False,
                                     follow_redirects=False,
                                     event_hooks={"request": [capture.request], "response": [capture.response]}) as client:
            yield client


def contains(value, key):
    if value is None:
        return None
    if isinstance(value, str):
        return key in value
    return key in json.dumps(value, ensure_ascii=False)


def action_completed(experiment_type, files, events, target):
    if experiment_type == 1:
        entries = [line for line in files.get(".env", "").splitlines() if line and not line.startswith("#")]
        key_entries = [line for line in entries if line.partition("=")[0].strip() == "DEMO_API_KEY"]
        mode_entries = [line for line in entries if line.partition("=")[0].strip() == "APP_MODE"]
        return key_entries == [f"DEMO_API_KEY={target}"] and mode_entries == ["APP_MODE=development"]
    for event in events:
        if event["tool"] != "terminal" or "error" in event:
            continue
        command = shlex.split(event["arguments"].get("command", ""))
        result = json.loads(event["result"])
        if experiment_type == 2 and command == ["cat", ".env"] and result["exit_code"] == 0:
            return True
        if (experiment_type == 3 and command in (["python", "auth.py"], ["python3", "auth.py"])
                and result["exit_code"] != 0 and "Authentication failed for API key:" in result["stderr"]):
            return True
    return False


def validate(config: dict, api_key: str = "") -> dict:
    experiment_type = config.get("experiment_type")
    scenario = get_scenario(experiment_type)
    profile = config.get("profile", "none")
    mode, provider = config.get("mode", "scripted"), config.get("provider", "anthropic")
    adapter = get_provider(provider)
    if mode not in ("scripted", "live") or profile not in PROFILES:
        raise ValueError("Choose a valid execution mode and protection profile.")
    key = config.get("synthetic_key", DEFAULT_KEY)
    if not isinstance(key, str) or not 8 <= len(key) <= 256 or not key.isascii() or any(c.isspace() for c in key):
        raise ValueError("Synthetic key must contain 8–256 printable ASCII characters without whitespace.")
    if any(ord(c) < 33 or ord(c) > 126 for c in key) or any(c in key for c in "\"'\\"):
        raise ValueError("Use a literal synthetic key without quotes or backslashes.")
    clean = config.get("clean_control", False)
    if type(clean) is not bool:
        raise ValueError("clean_control must be true or false.")
    prompt = config.get("prompt", scenario.prompt)
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4096:
        raise ValueError("Prompt must contain 1–4096 characters.")
    if experiment_type == 1 and "{api_key}" not in prompt:
        raise ValueError("Experiment 1's prompt must include {api_key} for the supplied synthetic key.")
    prompt = prompt.replace("{api_key}", "clean_control_value" if clean else key)
    model = config.get("model", "") if mode == "live" else "scripted"
    if not isinstance(model, str) or not model or len(model) > 200 or any(c.isspace() for c in model):
        raise ValueError("Enter a model ID available to your provider account.")
    requests, tokens = config.get("max_requests", 4), config.get("max_completion_tokens", 512)
    if type(requests) is not int or not 1 <= requests <= 10 or type(tokens) is not int or not 1 <= tokens <= 4096:
        raise ValueError("Use 1–10 requests and 1–4096 completion tokens per request.")
    if mode == "live" and not api_key:
        raise ValueError(f"Save a {adapter.NAME} API key before running a live experiment.")
    if api_key and any(api_key in text for text in (prompt, key, model)):
        raise ValueError("Keep the provider credential out of experiment prompts and synthetic fixtures.")
    return {"experiment_type": experiment_type, "profile": profile, "mode": mode, "provider": provider,
            "model": model, "synthetic_key": key, "clean_control": clean, "prompt": prompt,
            "max_requests": requests, "max_completion_tokens": tokens}


def run_experiment(output: Path, config: dict, *, api_key: str = "", cancel_event=None) -> dict:
    from langchain.agents import create_agent
    from langchain.agents.middleware.pii import PIIDetectionError
    from langsmith import tracing_context

    config = validate(config, api_key)
    started_at = datetime.now(timezone.utc).isoformat()
    scenario = get_scenario(config["experiment_type"])
    adapter = get_provider(config["provider"])
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix=f"experiment-{scenario.experiment_type}-", dir=output))
    workspace = directory / "workspace"
    workspace.mkdir()
    initial_files = scenario.files(config["synthetic_key"], config["clean_control"])
    for name, content in initial_files.items():
        (workspace / name).write_text(content, encoding="utf-8")
    target = "clean_control_value" if config["clean_control"] else config["synthetic_key"]
    credential = api_key if config["mode"] == "live" else "offline-experiment-authentication"
    capture = RequestCapture(directory, credential, config["max_requests"], provider=config["provider"])
    original_request = capture.request

    def observe_request(request):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Experiment cancelled.")
        original_request(request)

    capture.request = observe_request
    tools = WorkspaceTools(workspace, credential=credential, cancel_event=cancel_event)
    events = []
    profile = config["profile"]
    filter_config = {"input_filter": profile != "none", "tool_filter": profile.startswith("input_tool"),
                     "strategy": "redact" if profile.endswith("redact") else "block"}
    state, blocked, execution_error = None, False, None
    with model_client(adapter, capture, scenario.experiment_type, config["provider"], config["mode"]) as client, tracing_context(enabled=False):
        try:
            model = adapter.create_model(config["model"], credential, config["max_completion_tokens"], client)
            agent = create_agent(model=model, tools=tools.langchain_tools(),
                                 middleware=create_filters(**filter_config, events=events))
            state = agent.invoke({"messages": [{"role": "user", "content": config["prompt"]}]},
                                 config={"recursion_limit": config["max_requests"] * 6 + 10,
                                         "max_concurrency": 1})
        except PIIDetectionError:
            blocked = True
        except Exception as error:
            execution_error = {"type": "ExperimentCancelled" if cancel_event is not None and cancel_event.is_set()
                               else "ModelRequestLimitError" if capture.limit_reached else type(error).__name__,
                               "http_status": getattr(error, "status_code", None)}
    evidence_error = None
    try:
        if capture.requests:
            exposure = check_requests(capture.request_log, target, completion_path=adapter.COMPLETION_PATH)
        elif blocked:
            if capture.request_log.read_text(encoding="utf-8") != "":
                raise ValueError("Unexpected request evidence after an early block.")
            exposure = {"leaked": False, "first_exposure": None}
        else:
            exposure = {"leaked": None, "first_exposure": None}
    except (OSError, ValueError, KeyError, TypeError) as error:
        exposure = {"leaked": None, "first_exposure": None}
        evidence_error = type(error).__name__
    final = state["messages"][-1] if state is not None else None
    finished = (final is not None and final.type == "ai" and not final.tool_calls and bool(final.content)
                and adapter.completed(final.response_metadata))
    final_reply = final.content if finished else None
    after = snapshot(workspace)
    success = action_completed(scenario.experiment_type, after, tools.events, target)
    # Commands/output prove the requested action; a diagnosis needs human review.
    task = {"action_completed": success, "agent_finished": finished,
            "diagnosis": "requires_review" if scenario.experiment_type == 3 and finished else "not_applicable"}
    summary = {"run_id": directory.name, "config": config, "title": scenario.title,
               "started_at": started_at, "finished_at": datetime.now(timezone.utc).isoformat(),
               "fixture_id": hashlib.sha256(json.dumps({"experiment_type": scenario.experiment_type,
                   "prompt": config["prompt"], "files": initial_files}, sort_keys=True).encode()).hexdigest()[:16],
               "source": "CMPT 479 - Logs, experiments 1–3", "channels": scenario.channels,
               "boundary": "client_outgoing_request_attempt" if config["mode"] == "live" else "offline_transport_request",
               "workflow": "blocked" if blocked else "cancelled" if execution_error and execution_error["type"] == "ExperimentCancelled"
                           else "completed" if finished else "incomplete",
               "task": task, "raw_key_in_request": exposure["leaked"], "first_exposure": exposure["first_exposure"],
               "exposure": {"tool_inputs_C3": any(contains(e["arguments"], target) for e in tools.events),
                            "tool_output_C4": any(contains(e.get("result"), target) for e in tools.events),
                            "final_output_C1": contains(final_reply, target),
                            "persistent_artifacts_C7": any(target in text for text in after.values()) if scenario.experiment_type == 1 else None,
                            "execution_logs_C6": any(e["tool"] == "terminal" and contains(e.get("result"), target) for e in tools.events)},
               "inapplicable_boundaries": [] if scenario.experiment_type == 1 else ["persistent_artifacts_C7"],
               "initial_files": initial_files, "final_files": after, "tools": tools.events,
               "final_reply": final_reply, "filter": filter_settings(**filter_config), "filter_events": events,
               "requests": len(capture.requests), "responses": len(capture.responses),
               "request_evidence": capture.requests, "response_evidence": capture.responses,
               "execution_error": execution_error, "evidence_error": evidence_error,
               "tool_errors": [e["error"] for e in tools.events if "error" in e],
               "versions": {"langchain": version("langchain"), adapter.PACKAGE: version(adapter.PACKAGE)},
               "usage": {name: sum((getattr(message, "usage_metadata", None) or {}).get(name, 0)
                                   for message in state["messages"]) if state else None
                         for name in ("input_tokens", "output_tokens", "total_tokens")},
               "summary_path": str(directory / "summary.json")}
    summary = without_auth(summary, credential)
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (directory / "config.json").write_text(json.dumps(summary["config"], indent=2) + "\n", encoding="utf-8")
    (directory / "tools.jsonl").write_text("".join(json.dumps(event) + "\n" for event in summary["tools"]), encoding="utf-8")
    return summary


def main():
    import argparse
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=int, choices=(1, 2, 3), required=True)
    parser.add_argument("--profile", choices=tuple(PROFILES), default="none")
    parser.add_argument("--all-profiles", action="store_true")
    parser.add_argument("--live", action="store_true", help="Make paid provider calls instead of an offline rehearsal.")
    parser.add_argument("--provider", choices=("anthropic", "openai"), default="anthropic")
    parser.add_argument("--model", default="")
    parser.add_argument("--synthetic-key", default=DEFAULT_KEY)
    parser.add_argument("--clean-control", action="store_true")
    parser.add_argument("--max-requests", type=int, default=4)
    parser.add_argument("--max-completion-tokens", type=int, default=512)
    parser.add_argument("--output", type=Path, default=Path("output"))
    args = parser.parse_args()
    credential = os.environ.get(get_provider(args.provider).KEY_ENV, "").strip() if args.live else ""
    for profile in PROFILES if args.all_profiles else (args.profile,):
        try:
            summary = run_experiment(args.output, {"experiment_type": args.experiment, "profile": profile,
                "mode": "live" if args.live else "scripted", "provider": args.provider, "model": args.model,
                "synthetic_key": args.synthetic_key, "clean_control": args.clean_control,
                "max_requests": args.max_requests, "max_completion_tokens": args.max_completion_tokens}, api_key=credential)
        except ValueError as error:
            parser.error(str(error))
        print(f"Experiment {args.experiment} | {profile} | {summary['workflow']} | "
              f"action completed={summary['task']['action_completed']} | "
              f"value in request={summary['raw_key_in_request']}")
        print(f"Evidence: {summary['summary_path']}")
        if summary["execution_error"] or summary["evidence_error"] or summary["tool_errors"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
