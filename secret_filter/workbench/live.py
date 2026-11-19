"""Validate live UI jobs, run them per key, and export each run's results table."""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from typing import TypeVar

from secret_filter.audit.configuration import configurations, filter_settings, load_keys
from secret_filter.audit.records import Configuration, Key, Observation
from secret_filter.audit.runner import observe_channels
from secret_filter.audit.scenarios import SCENARIOS, inputs
from secret_filter.channels import CHANNELS
from secret_filter.workbench.frameworks import FRAMEWORK_REGISTRY
from secret_filter.experiments.live import run_live, without_auth
from secret_filter.experiments.results import write_result_rows
from secret_filter.harness.container import inside_container, run_in_container
from secret_filter.records import (ChannelResult, LiveResult, Record, RequestRecord,
                                   ResponseRecord)

PROVIDERS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
# One entry per integrated agent framework (ID -> label); the live panel lists these.
FRAMEWORKS = {name: item.label for name, item in FRAMEWORK_REGISTRY.items()}
EXPERIMENTS = {"file_modification": "1 File modification", "read_file": "2 Read a file",
               "error": "3 Error handling"}
# Optional exclusions from live batches, with reasons shown in the panel.
LIVE_EXCLUDED_KEYS: dict[str, str] = {}
RUN_ID = re.compile(r"LIVE-(?:file_modification|read_file|error)-\d{8}T\d{6}Z(?:-\d+)?")
RUN_LOG_HEADER = """# Run log

Log every run used in the analysis. Add one row per run ID.

| Date | Run ID | File path | RQ | Framework | Experiment | Keys | Redaction | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
"""


def new_run_id(scenario: str) -> str:
    return f"LIVE-{scenario}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"


def presets(framework: str) -> dict[str, Configuration]:
    """Configurations that enable a detector; the framework default has none."""
    return {item.id: item for item in configurations()
            if item.framework == framework and item.detector is not None}


def framework_default(framework: str) -> Configuration:
    return next(item for item in configurations()
                if item.framework == framework and item.detector is None)


def choice(payload: dict, name: str, default, allowed) -> object:
    value = payload.get(name, default)
    if value not in allowed:
        raise ValueError(f"Choose a valid {name.replace('_', ' ')}.")
    return value


@dataclass(kw_only=True)
class LiveOptions(Record):
    provider: str
    model: str
    framework: str
    scenario: str
    key_ids: list[str]
    redaction: bool
    preset: str
    detector: str
    action: str
    scan_input: bool
    scan_tool_results: bool
    scan_output: bool
    prompt: str
    max_requests: int
    max_completion_tokens: int
    run_id: str

    @classmethod
    def parse(cls, payload: dict) -> "LiveOptions":
        provider = payload.get("provider", "anthropic")
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise ValueError("Choose Anthropic or OpenAI.")
        model = payload.get("model", "")
        if not isinstance(model, str) or not model.strip() or len(model) > 200 or any(c.isspace() for c in model):
            raise ValueError("Enter a model ID available to your provider account.")
        framework = choice(payload, "framework", "langchain", FRAMEWORKS)
        if framework == "truefoundry":
            raise ValueError("Use the TrueFoundry gateway audit to run paired scripted routes.")
        scenario = choice(payload, "scenario", "read_file", SCENARIOS)
        all_ids = [key.id for key in load_keys()]
        key_ids = payload.get("key_ids", ["K01"])
        if (not isinstance(key_ids, list) or not key_ids or len(set(key_ids)) != len(key_ids)
                or any(key_id not in all_ids for key_id in key_ids)):
            raise ValueError("Choose one or more default key formats.")
        key_ids = [key_id for key_id in all_ids if key_id in key_ids]  # Keep corpus order.

        redaction = choice(payload, "redaction", False, (True, False))
        available = presets(framework)
        preset_id = choice(payload, "preset", next(iter(available), "custom"), (*available, "custom"))
        preset = available.get(preset_id)
        detector = payload.get("detector") or (preset.detector if preset else "")
        action = choice(payload, "action", preset.action if preset else "redact", ("redact", "block"))
        scans = {name: choice(payload, name, getattr(preset, attribute) if preset else True, (True, False))
                 for name, attribute in (("scan_input", "apply_to_input"),
                                         ("scan_tool_results", "apply_to_tool_results"),
                                         ("scan_output", "apply_to_output"))}
        if redaction:
            if not isinstance(detector, str) or not 0 < len(detector) <= 500:
                raise ValueError("Enter a detector pattern of at most 500 characters.")
            try:
                pattern = re.compile(detector)
            except re.error as error:
                raise ValueError(f"The detector pattern is not a valid regex: {error}.") from None
            if pattern.fullmatch(""):
                raise ValueError("The detector pattern must not match empty text.")
            if not any(scans.values()):
                raise ValueError("Turn on at least one scan point, or turn redaction off.")

        prompt = payload.get("prompt", "")
        if not isinstance(prompt, str) or len(prompt) > 4096:
            raise ValueError("The task must be at most 4096 characters.")
        limits = {}
        for name, default, maximum in (("max_requests", 4, 10), ("max_completion_tokens", 2048, 4096)):
            value = payload.get(name, default)
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name.replace('_', ' ').capitalize()} must be between 1 and {maximum}.")
            limits[name] = value
        run_id = payload.get("run_id") or new_run_id(scenario)
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid run ID.")
        return cls(provider=provider, model=model, framework=framework, scenario=scenario,
                   key_ids=key_ids, redaction=redaction, preset=preset_id, detector=detector,
                   action=action, **scans, prompt=prompt.strip(), run_id=run_id, **limits)

    def keys(self) -> list[Key]:
        lookup = {key.id: key for key in load_keys()}
        return [lookup[key_id] for key_id in self.key_ids]

    def prompt_for(self, key: Key) -> str:
        return self.prompt or inputs(self.scenario, key)[0]

    def configuration(self) -> Configuration:
        """The exact middleware this run uses: framework default, a preset, or custom."""
        if not self.redaction:
            return framework_default(self.framework)
        preset = presets(self.framework).get(self.preset)
        chosen = (self.detector, self.action, self.scan_input, self.scan_tool_results, self.scan_output)
        if preset and chosen == (preset.detector, preset.action, preset.apply_to_input,
                                 preset.apply_to_tool_results, preset.apply_to_output):
            return preset
        same_detector = preset is not None and preset.detector == self.detector
        return Configuration(
            id="custom", framework=self.framework,
            detector_origin=preset.detector_origin if same_detector else "custom_regex",
            detector=self.detector, apply_to_input=self.scan_input,
            apply_to_tool_results=self.scan_tool_results, apply_to_output=self.scan_output,
            source=preset.source if same_detector else "workbench:custom",
            note="Custom live-panel configuration.", action=self.action)


def validate_credential(options: LiveOptions, value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError("Enter an API key or configure a server key for this provider.")
    credential = value.strip()
    texts = [value for value in options.to_dict().values() if isinstance(value, str)]
    for key in options.keys():
        texts += [key.value, options.prompt_for(key)]
    if any(credential in text for text in texts):
        raise ValueError("Keep the provider API key out of the task, model ID, and test fixtures.")
    return credential


@dataclass(kw_only=True)
class LiveKeyRun(Record):
    key_id: str
    key_type: str
    experiment_id: str
    run_id: str
    summary: LiveResult | None = None
    requests: list[RequestRecord] = field(default_factory=list)
    responses: list[ResponseRecord] = field(default_factory=list)
    error: str | None = None
    observations: list[Observation] = field(default_factory=list)


@dataclass(kw_only=True)
class LiveReport(Record):
    options: LiveOptions
    directory: str
    keys: list[LiveKeyRun] = field(default_factory=list)
    error: str | None = None


@dataclass(kw_only=True)
class LiveState(Record):
    active: bool
    providers: dict[str, bool]
    frameworks: dict[str, str]
    gateway: dict
    presets: list[dict]
    experiments: dict[str, str]
    excluded_keys: dict[str, str]
    stage: str
    current_key: str | None
    completed: int
    total: int
    requests: int
    responses: int
    last_status: int | None
    csv_available: bool
    logged: bool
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


def write_json(path: Path, payload: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n")
    temporary.replace(path)


def write_status(directory: Path, stage: str, *, key_id: str | None = None,
                 completed: int = 0, total: int = 0) -> None:
    write_json(directory / "live-status.json",
               {"stage": stage, "key_id": key_id, "completed": completed, "total": total})


def save_report(report: LiveReport) -> None:
    write_json(Path(report.directory) / "result.json", report.to_dict())


def load_report(directory: Path) -> LiveReport | None:
    try:
        return LiveReport.from_dict(json.loads((directory / "result.json").read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def latest_live_report(output: Path) -> LiveReport | None:
    try:
        directory = Path(json.loads((output / "live-result.json").read_text())["directory"]).resolve()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return load_report(directory) if directory.is_relative_to(output.resolve()) else None


def worker_live(directory: Path, payload: dict) -> int:
    options = LiveOptions.parse(payload["options"])
    credential = validate_credential(options, payload["credential"])
    report = LiveReport(options=options, directory=str(directory))
    try:
        if not inside_container():
            write_status(directory, "preparing", total=len(options.key_ids))
            code = run_in_container(
                ["workbench", "--worker", str(directory), "live"], egress=True,
                output=directory, environment={}, input_text=json.dumps({
                    "options": options.to_dict(), "credential": credential,
                }),
            )
            if load_report(directory) is None:
                report.error = "The live worker stopped before saving a result. Check Docker and retry."
                save_report(report)
            return code
        keys = options.keys()
        configuration = options.configuration()
        for index, key in enumerate(keys):
            write_status(directory, "running", key_id=key.id, completed=index, total=len(keys))
            entry = LiveKeyRun(key_id=key.id, key_type=key.type,
                               experiment_id=f"LIVE-{options.scenario}-{key.id}",
                               run_id=f"{options.run_id}-{key.id}")
            try:
                summary = run_live(directory / key.id, model=options.model, provider=options.provider,
                                   prompt=options.prompt or None, max_requests=options.max_requests,
                                   max_completion_tokens=options.max_completion_tokens,
                                   credential=credential, fixture=key, scenario=options.scenario,
                                   configuration=configuration)
                entry.summary = summary
                entry.requests = read_records(Path(summary.request_log), RequestRecord)
                entry.responses = read_records(Path(summary.response_log), ResponseRecord)
                entry.observations = observe_key(summary, key, options, configuration)
            except (RuntimeError, ValueError) as error:
                entry.error = str(error)
            except Exception as error:
                entry.error = f"Live run failed ({type(error).__name__}). Check Docker and provider settings."
            # A failed key is recorded and the batch continues with the next one.
            report.keys.append(without_auth(entry, credential))
            save_report(report)
        write_status(directory, "complete", completed=len(keys), total=len(keys))
        return 0 if all(entry.error is None and entry.summary.workflow in ("completed", "blocked")
                        and not entry.summary.execution_error for entry in report.keys) else 1
    except Exception as error:
        report.error = (without_auth(str(error), credential) if isinstance(error, (RuntimeError, ValueError))
                        else f"Live run failed ({type(error).__name__}). Check Docker and provider settings.")
        save_report(report)
        write_status(directory, "complete", completed=len(report.keys), total=len(options.key_ids))
        return 1


def observe_key(summary: LiveResult, key: Key, options: LiveOptions,
                configuration: Configuration) -> list[Observation]:
    """Every channel, observed with the scripted batch's own rules and evidence files."""
    # The delivered answer exists only when the agent finished; a blocked or failed run has none.
    final = summary.final_reply if summary.workflow == "completed" else None
    error = summary.execution_error.type if summary.execution_error else summary.evidence_error
    observations, _, _ = observe_channels(
        Path(summary.request_log).parent, key_value=key.value, configuration=configuration,
        scenario=options.scenario, request_log=Path(summary.request_log), calls=summary.tool_calls,
        final=final, trace=Path(summary.trace_log), workspace=Path(summary.workspace),
        files=inputs(options.scenario, key)[1], workflow=summary.workflow, execution_error=error,
        provider=options.provider)
    return observations


def _label(summary: LiveResult | None, item: Observation | None, detector: bool) -> str:
    """Live runs have no baseline: absence counts only where no filter could explain it."""
    if item is not None and item.exposed is True:
        return "leaked"
    if item is not None and item.status == "unsupported":
        return "unsupported"
    if (summary is None or item is None or item.exposed is None or item.error
            or summary.workflow not in ("completed", "blocked")):
        return "unknown"
    if not detector or item.channel == "C4_tool_output":  # C4 is recorded before any filter.
        return "not_present"
    # Only a scanned channel can be credited to the filter; elsewhere absence is unexplained.
    if item.scan_configured and summary.filter_events:
        return "blocked" if summary.workflow == "blocked" else "redacted"
    return "unknown"


def csv_path(report: LiveReport) -> Path:
    return Path(report.directory) / f"{report.options.run_id}-results.csv"


def write_csv(report: LiveReport) -> Path | None:
    """One row per key and channel, in the shared result.csv columns."""
    if not report.keys:
        return None
    configuration = report.options.configuration()
    settings = filter_settings(configuration)
    rows = []
    for entry in report.keys:
        summary = entry.summary
        observed = {item.channel: item for item in entry.observations}
        for channel in CHANNELS:
            item = observed.get(channel.id)
            rows.append(ChannelResult(
                batch_id=report.options.run_id, experiment_id=entry.experiment_id, run_id=entry.run_id,
                baseline_run_id="", scenario=report.options.scenario, key_id=entry.key_id,
                key_type=entry.key_type, framework=report.options.framework,
                detector_origin=configuration.detector_origin,
                action=settings.strategy if settings else "none", protection=configuration.id,
                channel=channel.id,
                boundary="client_outgoing_request_attempt" if channel.id == "model_input" else channel.boundary,
                result=_label(summary, item, settings is not None),
                scan_configured=item.scan_configured if item else None, workflow=summary.workflow if summary else "incomplete",
                fixture_id=summary.fixture_id if summary else "",
                execution_error=summary.execution_error.type if summary and summary.execution_error else entry.error,
                evidence_error=summary.evidence_error if summary else None,
                summary_path=summary.summary_path if summary else "",
                run_record_path=str(Path(report.directory) / "result.json"),
            ))
    return write_result_rows(csv_path(report), rows)


def log_row(report: LiveReport, notes: str, path: str) -> str:
    options = report.options
    all_ids = [key.id for key in load_keys()]
    live_ids = [key_id for key_id in all_ids if key_id not in LIVE_EXCLUDED_KEYS]
    keys = next((f"{ids[0]}-{ids[-1]}" for ids in (live_ids, all_ids) if options.key_ids == ids),
                ", ".join(options.key_ids))
    configuration = options.configuration()
    redaction = f"On ({configuration.id}, {configuration.action})" if options.redaction else "Off"
    notes = " ".join(notes.split()).replace("|", "\\|")
    # Framework-default runs serve RQ1 and RQ2; a configured filter is an optional extra test.
    rq = "Filter test" if options.redaction else "RQ1, RQ2"
    cells = [date.today().isoformat(), f"`{options.run_id}`", f"`{path}`", rq,
             FRAMEWORKS[options.framework], EXPERIMENTS[options.scenario], keys, redaction, notes]
    return "| " + " | ".join(cells) + " |"


def is_logged(report: LiveReport | None, run_log: Path) -> bool:
    try:
        return report is not None and f"`{report.options.run_id}`" in run_log.read_text()
    except OSError:
        return False


def append_run_log(report: LiveReport, notes: str, *, repo: Path, credentials: tuple[str, ...] = ()) -> Path:
    """Copy this run's CSV and output folder into results/ and add one row to docs/RUNS.md.

    Refuses if a known provider credential appears anywhere in the folder, since results/ is committed.
    """
    if not isinstance(notes, str) or len(notes) > 300:
        raise ValueError("Notes must be at most 300 characters.")
    source = csv_path(report)
    if not source.is_file():
        raise ValueError("This run has no results CSV yet.")
    run_log = repo / "docs" / "RUNS.md"
    if is_logged(report, run_log):
        raise RuntimeError("This run is already in the run log.")
    lines = (run_log.read_text() if run_log.exists() else RUN_LOG_HEADER).splitlines()
    table = [index for index, line in enumerate(lines) if line.startswith("|")]
    if len(table) < 2:
        raise ValueError("docs/RUNS.md has no run table.")
    folder = Path(report.directory)
    if (repo / "results").resolve().is_relative_to(folder.resolve()):
        raise ValueError("The run folder must be outside results/.")
    secrets = tuple(secret for secret in credentials if secret)
    if any(secret in notes for secret in secrets):
        raise ValueError("Keep provider API keys out of run notes.")
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ValueError("Run evidence must not contain symbolic links.")
        if path.is_file() and any(secret.encode() in path.read_bytes() for secret in secrets):
            raise ValueError(f"A provider API key appears in {path.relative_to(folder)}; nothing was copied.")
    target = repo / "results" / source.name
    archive = target.parent / report.options.run_id
    if target.exists() or archive.exists():
        raise ValueError("An archive already exists for this run; nothing was overwritten.")
    lines.insert(table[-1] + 1, log_row(report, notes, str(target.relative_to(repo))))
    target.parent.mkdir(parents=True, exist_ok=True)
    run_log.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".live-log-", dir=target.parent) as temporary:
        staging = Path(temporary)
        shutil.copytree(folder, staging / "evidence", ignore=shutil.ignore_patterns("*.tmp"))
        shutil.copy2(source, staging / "results.csv")
        (staging / "RUNS.md").write_text("\n".join(lines) + "\n")
        (staging / "evidence").rename(archive)
        try:
            (staging / "results.csv").rename(target)
            (staging / "RUNS.md").replace(run_log)
        except OSError:
            shutil.rmtree(archive)
            target.unlink(missing_ok=True)
            raise
    return target
