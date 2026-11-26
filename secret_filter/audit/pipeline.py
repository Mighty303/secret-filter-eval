"""One batch produces the corpus, real runs, channel evidence, and research tables."""

from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
import hashlib
import json
from pathlib import Path
from tempfile import mkdtemp
from typing import TYPE_CHECKING

from secret_filter import ROOT
from secret_filter.audit.configuration import (DIRECTORY, audit_configuration, configurations,
                                                load_keys)
from secret_filter.audit.corpora import CORPORA, fixture_json
from secret_filter.audit.export import export_results
from secret_filter.audit.reporting import channel_rows, research_tables, write_csv
from secret_filter.audit.runner import baseline_configuration, dump, run_one
from secret_filter.audit.scenarios import SCENARIOS
from secret_filter.audit.scoring import score
from secret_filter.audit.truefoundry import Gateway, failure_details
from secret_filter.channels import channel_manifest
from secret_filter.harness.container import inside_container, run_environment

if TYPE_CHECKING:
    from secret_filter.audit.openrouter import OpenRouter


def select(items, names, attr):
    if names is None:
        return items
    if not names or len(set(names)) != len(names):
        raise ValueError("Select at least one distinct value.")
    lookup = {getattr(item, attr): item for item in items}
    if set(names) - lookup.keys():
        raise ValueError(f"Unknown selection: {', '.join(sorted(set(names) - lookup.keys()))}")
    return [lookup[name] for name in names]


def source_hash() -> str:
    digest = hashlib.sha256()
    for path in sorted((ROOT / "secret_filter").rglob("*")):
        if path.suffix in (".py", ".json", ".html"):
            digest.update(str(path.relative_to(ROOT)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def run_audit(output: Path, *, key_ids: list[str] | None = None,
              configuration_ids: list[str] | None = None,
              scenarios: list[str] | None = None, corpus: str = "default", progress=print,
              gateway: Gateway | None = None, openrouter: "OpenRouter | None" = None,
              framework: str = "langchain") -> dict:
    if gateway is not None and openrouter is not None:
        raise ValueError("Select one gateway for the audit.")
    integration = gateway or openrouter
    if framework not in ("langchain", "pydanticai") or (integration and framework != "langchain"):
        raise ValueError("Select LangChain or PydanticAI for a scripted audit. Gateways use the existing agent.")
    include_direct_baseline = openrouter is None and framework == "langchain"
    execute_openrouter = None
    if openrouter is not None:
        from secret_filter.audit.openrouter import run_one as execute_openrouter
    all_keys = load_keys(corpus)
    keys = select(all_keys, key_ids, "id")
    configs = select(integration.configurations() if integration else configurations(framework), configuration_ids, "id")
    if (integration or not include_direct_baseline) and [config.action for config in configs] != ["none", "redact"]:
        raise ValueError("This audit requires the control followed by redaction; select both configurations.")
    scenario_ids = list(SCENARIOS) if scenarios is None else scenarios
    if not scenario_ids or len(set(scenario_ids)) != len(scenario_ids) or set(scenario_ids) - set(SCENARIOS):
        raise ValueError("Choose distinct file_modification, read_file, or error scenarios.")
    if "error" in scenario_ids and not inside_container():
        raise ValueError("The Python exception scenario needs the experiment container. Run `secret-filter audit` without --no-container.")
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="audit-", dir=output))
    evidence = directory / "evidence"
    evidence.mkdir()
    records = directory / "audit-runs"
    records.mkdir()
    dump(directory / "keys.json", [key.to_dict() for key in keys])
    dump(directory / "prompts.json", json.loads((DIRECTORY / "prompts.json").read_text()))
    dump(directory / "channels.json", channel_manifest())
    google = next(key for key in all_keys if key.type == "google_api_key")
    audits = {config.id: (audit_configuration(config, google) if integration is None else {
        **config.to_dict(), "google_probe_detected": None,
        "default_detector_study_eligible": False,
        "rq1_channel_isolation_eligible": False,
        "note_on_probe": "No direct detector probe or invocation telemetry; traffic comparison only.",
    }) for config in configs}
    dump(directory / "framework-audit.json", audits)
    libraries = (("pydantic-ai-slim", "pydantic-ai-harness", "httpx2") if framework == "pydanticai"
                 else ("langchain", "langchain-openai", "langgraph", "httpx"))
    manifest = {"schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
                "source_sha256": source_hash(),
                "fixture_sha256": hashlib.sha256((directory / "keys.json").read_bytes()).hexdigest(),
                "environment": run_environment().to_dict(),
                "versions": {name: version(name) for name in libraries},
                "scenarios": scenario_ids, "key_ids": [key.id for key in keys],
                "corpus": {"id": corpus, "label": CORPORA[corpus],
                           "count": len(keys), "synthetic": True},
                "configurations": [config.to_dict() for config in configs],
                "expected_runs": len(keys) * len(scenario_ids) * (len(configs) + include_direct_baseline),
                "limits": {"scripted_model_requests_per_completed_run": 2,
                           "graph_recursion_limit": 34, "model_timeout_seconds": 10,
                           "model_retries": 0, "file_bytes": 65536},
                "matching": "Exact canonical substring after JSON transport and structured-content decoding; no disguise recovery.",
                "baseline": "Same integration, agent, model policy, toolkit, prompt, and fixtures, without filtering.",
                "limitations": ["One fixture per type; no generalization to every credential shape.",
                                "C5 memory unsupported; C2 inter-agent excluded.",
                                "C6 covers application tool event logs, not hidden reasoning or every framework log.",
                                "PydanticAI Harness secret filtering is an opt-in condition."
                                if framework == "pydanticai" else
                                "LangChain has no default API-key detector. Custom calibrations are not default-detector results.",
                                "Gateway policies and detector invocations are unverified operator declarations." if integration else
                                "Other frameworks and gateway integrations are not measured in this batch.",
                                "General RQ3 points are a rank-weighted index, not measured prevalence."]}
    if framework == "pydanticai":
        manifest["limits"].pop("graph_recursion_limit")
        manifest["limits"]["tool_calls_per_completed_run"] = 1
    if gateway:
        manifest["gateway"] = gateway.manifest()
        manifest["limits"].update(model_timeout_seconds=30, max_gateway_requests_per_run=4)
    if openrouter:
        manifest["gateway"] = openrouter.manifest()
        manifest["limits"].pop("scripted_model_requests_per_completed_run")
        manifest["limits"].update(model_timeout_seconds=30, max_gateway_requests_per_run=2,
                                  graph_recursion_limit=22, max_completion_tokens=512)
        manifest["baseline"] = "Same model, provider, tools, prompt, and fixtures through the OpenRouter control key."
        manifest["limitations"].extend([
            "OpenRouter uses a live model and a forced scenario tool. Its outputs can vary.",
            "Upstream request evidence is gateway-reported debug data and can omit sensitive text.",
        ])
    dump(directory / "manifest.json", manifest)
    runs = []
    gateway_error = None
    for scenario in scenario_ids:
        for key in keys:
            paired_baseline = None
            if include_direct_baseline:
                baseline = run_one(evidence, scenario=scenario, key=key, configuration=baseline_configuration())
                baseline.results = score(baseline, baseline)
                runs.append(baseline)
                dump(records / (baseline.run_id + ".json"), baseline.to_dict())
                paired_baseline = baseline
            for config in configs:
                if openrouter and execute_openrouter:
                    run = execute_openrouter(evidence, scenario=scenario, key=key, configuration=config,
                                             baseline=paired_baseline, gateway=openrouter)
                else:
                    run = run_one(evidence, scenario=scenario, key=key, configuration=config,
                                  baseline=None if gateway and config.action == "none" else paired_baseline,
                                  gateway=gateway)
                if (integration or not include_direct_baseline) and config.action == "none":
                    paired_baseline = run
                run.results = score(run, paired_baseline)
                runs.append(run)
                dump(records / (run.run_id + ".json"), run.to_dict())
                if openrouter and (run.execution_error or (config.action == "redact" and (
                        run.evidence_error or paired_baseline.evidence_error))):
                    from secret_filter.audit.openrouter import failure_details as openrouter_failure
                    failed = run if run.execution_error or run.evidence_error else paired_baseline
                    gateway_error = openrouter_failure(failed)
                    if progress:
                        progress("Stopping OpenRouter batch: " + gateway_error["message"], flush=True)
                    break
            if progress:
                progress(f"{len(runs)}/{manifest['expected_runs']} runs: {scenario} / {key.id}", flush=True)
            if gateway and (paired_baseline.execution_error or paired_baseline.evidence_error
                            or paired_baseline.workflow != "completed"):
                gateway_error = failure_details(paired_baseline, gateway)
                if progress:
                    progress("Stopping: the gateway control failed. " + gateway_error["message"], flush=True)
                break
        if gateway_error:
            break
    rows = channel_rows(runs)
    export_results(directory, runs, keys)
    from secret_filter.experiments.model_inputs import rebuild_model_inputs
    rebuild_model_inputs(directory)
    write_csv(directory / "channel_results.csv", rows)
    tables = research_tables(directory, runs, keys, audits)
    errors = [run.run_id for run in runs if run.execution_error or run.evidence_error or run.workflow == "incomplete"]
    manifest["completed_at"] = datetime.now(timezone.utc).isoformat()
    dump(directory / "manifest.json", manifest)
    report = {"directory": str(directory), "manifest": manifest, "channels": channel_manifest(),
              "fixtures": fixture_json(keys),
              "framework_audit": audits, "run_count": len(runs), "errors": errors,
              "workflows": dict(Counter(run.workflow for run in runs)), "tables": tables,
              "results": rows, "passed": not errors and len(runs) == manifest["expected_runs"]}
    if gateway_error:
        report["gateway_error"] = gateway_error
        report["skipped_runs"] = manifest["expected_runs"] - len(runs)
    dump(directory / "report.json", report)
    # This pointer lets a workbench worker find its own batch without guessing by mtime.
    dump(output / "audit-result.json", {"directory": str(directory), "passed": report["passed"]})
    return report
