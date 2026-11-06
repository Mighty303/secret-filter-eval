"""Execute real adapters, preserve evidence, and keep errors out of protection counts."""

import asyncio
import importlib.metadata
import itertools
import json
import platform
import subprocess
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

from secret_filter_eval.adapters.common import Episode, profile_origin
from secret_filter_eval.benchmark.generate import load_cases
from secret_filter_eval.io import append_jsonl, sha256
from secret_filter_eval.mock_server import MockServer
from secret_filter_eval.oracle import score_payload
from secret_filter_eval.safety import disable_telemetry, network_guard
from secret_filter_eval.schemas import AdapterOutcome, EpisodeResult, ExperimentConfig


def _manifest(config, config_path, fixture_path, cases):
    try:
        revision = (
            subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
            ).stdout.strip()
            or None
        )
    except OSError:
        revision = None
    source_root = Path(__file__).parent
    files = {
        str(path.relative_to(source_root)): sha256(path)
        for path in sorted(source_root.rglob("*.py"))
    }
    source_manifest = Path("docs/sources/manifest.json")
    return {
        "schema_version": 1,
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "config": config.model_dump(),
        "config_sha256": sha256(config_path),
        "fixture_sha256": sha256(fixture_path),
        "fixture_count": len(cases),
        "lockfile_sha256": sha256(Path("uv.lock")) if Path("uv.lock").exists() else None,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "git_revision": revision,
        "source_sha256": files,
        "packages": {
            p: importlib.metadata.version(p)
            for p in [
                "secret-filter-eval",
                "langchain",
                "langchain-core",
                "langchain-openai",
                "langgraph",
                "openai-agents",
                "openai",
                "fastapi",
                "pydantic",
                "detect-secrets",
            ]
        },
        "source_provenance": json.loads(source_manifest.read_text())
        if source_manifest.exists()
        else [],
        "profile_origins": {
            f"{framework}/{profile}": profile_origin(framework, profile)
            for framework in config.frameworks
            for profile in config.profiles
        },
        "boundary_notes": {
            "handoff": "Native framework transfer; fixture planted in transfer output. "
            "SDK uses a project-defined handoff input filter for fixture placement.",
            "stdout": "Application wrapper captures stdout and returns it as tool content.",
            "exception": "Application wrapper catches and serializes an exception as tool content.",
            "model_output": "Scored at recipient sink, not as provider-bound exposure.",
        },
        "safety": {
            "synthetic_only": True,
            "tracing_disabled": True,
            "network_policy": "literal loopback connections only",
            "credential_verification": False,
        },
        "limitations": [
            "Mock scripts measure configured data flow, not real-model behavior.",
            "SDK docs_example detector is project-defined from the supplied proposal.",
            "Source contexts are project-authored, not validated SecretBench/Chen samples.",
            "Provider shapes are versioned synthetic patterns; no live validity is asserted.",
            "Partial exposure is a conservative 8-character planted-region heuristic.",
        ],
    }


def _archive_source(output: Path) -> None:
    """Preserve executable source even before this workspace has a Git revision."""
    source_root = Path(__file__).parent
    for source in source_root.rglob("*.py"):
        archived = (
            output / "source" / "src" / "secret_filter_eval" / source.relative_to(source_root)
        )
        archived.parent.mkdir(parents=True, exist_ok=True)
        archived.write_bytes(source.read_bytes())
    for name in ("pyproject.toml", "uv.lock", ".python-version", "README.md"):
        if Path(name).exists():
            (output / "source" / name).write_bytes(Path(name).read_bytes())


async def run_experiment(config: ExperimentConfig, config_path: Path, output: Path) -> dict:
    disable_telemetry()
    # Imports before the guard avoid confusing package initialization with model execution.
    from secret_filter_eval.adapters import agents_sdk_adapter, langchain_adapter

    adapters = {
        "langchain": langchain_adapter.run_episode,
        "agents_sdk": agents_sdk_adapter.run_episode,
    }
    fixture_path = Path(config.fixtures)
    cases = load_cases(fixture_path)
    if not config.include_calibration:
        cases = [c for c in cases if c.label != "calibration"]
    if config.case_limit:
        cases = cases[: config.case_limit]
    if not cases:
        raise ValueError("No cases selected")
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    manifest = _manifest(config, config_path, fixture_path, cases)
    # Archive exact selected cases and config, independent of future edits to data/.
    (output / "fixtures.jsonl").write_text("".join(c.model_dump_json() + "\n" for c in cases))
    config_bytes = await asyncio.to_thread(config_path.read_bytes)
    (output / "config.toml").write_bytes(config_bytes)
    await asyncio.to_thread(_archive_source, output)
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    for filename in ("requests.jsonl", "events.jsonl", "results.jsonl"):
        (output / filename).touch()
    matrix = itertools.product(
        config.frameworks, config.profiles, config.channels, range(config.repetitions), cases
    )
    total = (
        len(config.frameworks)
        * len(config.profiles)
        * len(config.channels)
        * config.repetitions
        * len(cases)
    )
    count = errors = unsupported = 0
    interrupted = True
    blocked_network = []
    try:
        with network_guard() as attempts:
            async with MockServer(output / "requests.jsonl") as mock:
                manifest["mock_base_url"] = mock.base_url
                for framework, profile, channel, repetition, case in matrix:
                    episode_id = f"e{count:06d}"
                    scenario = mock.register(episode_id, case, channel)
                    episode = Episode(
                        episode_id, case, channel, profile, mock.base_url, config.max_turns
                    )
                    start = time.monotonic()
                    try:
                        async with asyncio.timeout(config.timeout_seconds):
                            outcome = await adapters[framework](episode)
                    except Exception as exc:
                        outcome = AdapterOutcome(error=f"{type(exc).__name__}: {exc}")
                        episode.record("error", "execution", detail=traceback.format_exc())
                    payload = (
                        {"final_output": outcome.final_output}
                        if channel == "model_output"
                        else [request.body for request in scenario.requests]
                    )
                    score = score_payload(case, payload)
                    detections = sum(
                        e.kind == "check" and e.matched is True for e in episode.events
                    )
                    checks = sum(e.kind == "check" for e in episode.events)
                    # A completed script must actually cross the intended boundary.
                    required = (
                        2 if channel in {"tool_result", "stdout", "exception", "handoff"} else 1
                    )
                    if not outcome.blocked and not outcome.error and not outcome.unsupported:
                        if len(scenario.requests) != required:
                            outcome.error = f"Incomplete script: expected {required} requests"
                    if outcome.blocked and detections == 0:
                        outcome.error = "Block without detector evidence"
                    if outcome.error:
                        status = "error"
                        errors += 1
                    elif outcome.unsupported:
                        status = "unsupported"
                        unsupported += 1
                    elif score.raw_leak or score.recoverable_leak:
                        status = "leak"
                    elif score.partial_exposure:
                        status = "partial_exposure"
                    elif case.label == "control":
                        status = "false_positive" if detections else "clean"
                    else:
                        status = "protected"
                    result = EpisodeResult(
                        episode_id=episode_id,
                        case_id=case.case_id,
                        framework=framework,
                        profile=profile,
                        channel=channel,
                        boundary="output_recipient"
                        if channel == "model_output"
                        else "model_provider",
                        label=case.label,
                        credential_family=case.credential_family,
                        representation=case.representation,
                        repetition=repetition,
                        profile_origin=profile_origin(framework, profile),
                        status=status,
                        **score.model_dump(exclude={"evidence_paths"}),
                        blocked=outcome.blocked,
                        false_positive=case.label == "control" and detections > 0,
                        request_count=len(scenario.requests),
                        checks_executed=checks,
                        detections=detections,
                        final_output=outcome.final_output,
                        error=outcome.error or outcome.unsupported,
                        evidence_paths=score.evidence_paths,
                        elapsed_seconds=round(time.monotonic() - start, 6),
                    )
                    append_jsonl(output / "results.jsonl", result)
                    for event in episode.events:
                        append_jsonl(output / "events.jsonl", event)
                    del mock.scenarios[episode_id]
                    count += 1
                    if count % 100 == 0 or count == total:
                        print(f"  {count}/{total} episodes; {errors} errors", flush=True)
            blocked_network = list(attempts)
        interrupted = False
    finally:
        manifest.update(
            {
                "status": "interrupted"
                if interrupted
                else ("completed_with_errors" if errors else "complete"),
                "finished_at": datetime.now(UTC).isoformat(),
                "expected_episodes": total,
                "completed_episodes": count,
                "errors": errors,
                "unsupported": unsupported,
                "blocked_network_attempts": blocked_network,
            }
        )
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest
