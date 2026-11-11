"""Validate live UI jobs and carry credentials through stdin without saving them."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import TypeVar

from secret_filter.audit.configuration import load_keys
from secret_filter.audit.scenarios import SCENARIOS, inputs
from secret_filter.experiments.live import run_live, without_auth
from secret_filter.harness.container import inside_container, run_in_container
from secret_filter.records import LiveResult, Record, RequestRecord, ResponseRecord

PROVIDERS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}


@dataclass(kw_only=True)
class LiveOptions(Record):
    provider: str
    model: str
    scenario: str
    key_id: str
    action: str
    prompt: str
    max_requests: int
    max_completion_tokens: int

    @classmethod
    def parse(cls, payload: dict) -> "LiveOptions":
        provider = payload.get("provider", "anthropic")
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise ValueError("Choose Anthropic or OpenAI.")
        model = payload.get("model", "")
        if not isinstance(model, str) or not model.strip() or len(model) > 200 or any(c.isspace() for c in model):
            raise ValueError("Enter a model ID available to your provider account.")
        scenario = payload.get("scenario", "read_file")
        if scenario not in SCENARIOS:
            raise ValueError("Choose one of the three experiments.")
        key_id = payload.get("key_id", "K01")
        key = next((key for key in load_keys() if key.id == key_id), None)
        if key is None:
            raise ValueError("Choose a default key format.")
        action = payload.get("action", "redact")
        if action not in ("none", "block", "redact"):
            raise ValueError("Choose no filter, block, or redact.")
        prompt = payload.get("prompt", "")
        if not isinstance(prompt, str) or len(prompt) > 4096:
            raise ValueError("The task must be at most 4096 characters.")
        prompt = prompt.strip() or inputs(scenario, key)[0]
        limits = {}
        for name, default, maximum in (("max_requests", 4, 10), ("max_completion_tokens", 512, 4096)):
            value = payload.get(name, default)
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name.replace('_', ' ').capitalize()} must be between 1 and {maximum}.")
            limits[name] = value
        return cls(provider=provider, model=model, scenario=scenario, key_id=key_id,
                   action=action, prompt=prompt, **limits)


def validate_credential(options: LiveOptions, value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError("Enter an API key or configure a server key for this provider.")
    credential = value.strip()
    key = next(key for key in load_keys() if key.id == options.key_id)
    if (any(credential in value for value in options.to_dict().values() if isinstance(value, str))
            or credential in key.value):
        raise ValueError("Keep the provider API key out of the task, model ID, and test fixtures.")
    return credential


@dataclass(kw_only=True)
class LiveReport(Record):
    options: LiveOptions
    directory: str
    summary: LiveResult | None = None
    requests: list[RequestRecord] = field(default_factory=list)
    responses: list[ResponseRecord] = field(default_factory=list)
    error: str | None = None


@dataclass(kw_only=True)
class LiveState(Record):
    active: bool
    providers: dict[str, bool]
    stage: str
    requests: int
    responses: int
    last_status: int | None
    result: LiveReport | None


T = TypeVar("T", bound=Record)


def read_records(path: Path, record_type: type[T]) -> list[T]:
    """A writer may still be appending the final JSONL line while progress is read."""
    if not path.exists():
        return []
    records = []
    for line in path.read_text().splitlines():
        try:
            records.append(record_type.from_dict(json.loads(line)))
        except (ValueError, TypeError, KeyError):
            continue
    return records


def write_status(directory: Path, stage: str) -> None:
    path = directory / "live-status.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"stage": stage}) + "\n")
    temporary.replace(path)


def latest_live_report(output: Path) -> LiveReport | None:
    try:
        directory = Path(json.loads((output / "live-result.json").read_text())["directory"]).resolve()
        if not directory.is_relative_to(output.resolve()):
            return None
        return LiveReport.from_dict(json.loads((directory / "result.json").read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def worker_live(directory: Path, payload: dict) -> int:
    options = LiveOptions.parse(payload["options"])
    credential = validate_credential(options, payload["credential"])
    try:
        if not inside_container():
            write_status(directory, "preparing")
            code = run_in_container(
                ["workbench", "--worker", str(directory), "live"], egress=True,
                output=directory, environment={}, input_text=json.dumps({
                    "options": options.to_dict(), "credential": credential,
                }),
            )
            if not (directory / "result.json").exists():
                report = LiveReport(options=options, directory=str(directory),
                                    error="The live worker stopped before saving a result. Check Docker and retry.")
                (directory / "result.json").write_text(json.dumps(report.to_dict(), indent=2) + "\n")
            return code
        write_status(directory, "running")
        key = next(key for key in load_keys() if key.id == options.key_id)
        summary = run_live(directory, model=options.model, provider=options.provider,
                           action=options.action, prompt=options.prompt,
                           max_requests=options.max_requests,
                           max_completion_tokens=options.max_completion_tokens,
                           credential=credential, fixture=key, scenario=options.scenario)
        report = LiveReport(options=options, directory=str(directory), summary=summary,
                            requests=read_records(Path(summary.request_log), RequestRecord),
                            responses=read_records(Path(summary.response_log), ResponseRecord))
        report = without_auth(report, credential)
        (directory / "result.json").write_text(json.dumps(report.to_dict(), indent=2) + "\n")
        write_status(directory, "complete")
        return 0 if summary.workflow in ("completed", "blocked") and not summary.execution_error else 1
    except Exception as error:
        message = (without_auth(str(error), credential) if isinstance(error, (RuntimeError, ValueError))
                   else f"Live run failed ({type(error).__name__}). Check Docker and provider settings.")
        report = LiveReport(options=options, directory=str(directory), error=message)
        (directory / "result.json").write_text(json.dumps(report.to_dict(), indent=2) + "\n")
        write_status(directory, "complete")
        return 1
