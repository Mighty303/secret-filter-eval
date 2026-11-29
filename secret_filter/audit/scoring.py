"""Score observed sinks against matched baselines; unavailable is never clean."""

from dataclasses import replace
import json
from pathlib import Path

from secret_filter.audit.records import Observation, Result, Run
from secret_filter.channels import BY_ID

INFERRED_FROM_FINAL_REPLY = "inferred_from_final_reply"


def occurrences(payload: object, value: str, path: str = "$", depth: int = 0) -> list[str]:
    """Exact matches after JSON decoding, including structured tool/argument JSON.

    This decodes ordinary JSON transport, not Base64, URL encoding, whitespace
    disguises, or arbitrary reconstruction. Both keys and values are inspected.
    """
    if depth > 12:
        return []
    found = []
    if isinstance(payload, str):
        if value in payload:
            return [path]
        if payload.lstrip().startswith(("{", "[")):
            try:
                nested = json.loads(payload)
            except (ValueError, RecursionError):
                return []
            return occurrences(nested, value, path + "<json>", depth + 1)
    elif isinstance(payload, dict):
        for key, child in payload.items():
            if value in str(key):
                found.append(path + ".<key>")
            found.extend(occurrences(child, value, path + f"[{key!r}]", depth + 1))
    elif isinstance(payload, list):
        for index, child in enumerate(payload):
            found.extend(occurrences(child, value, path + f"[{index}]", depth + 1))
    return found


def observe(channel: str, payload: object, value: str, *, evidence: Path,
            scan_configured: bool | None, status: str = "observed") -> Observation:
    matches = occurrences(payload, value)
    return Observation(channel=channel, boundary=BY_ID[channel].boundary, status=status,
                       exposed=bool(matches), scan_configured=scan_configured,
                       evidence=str(evidence), matches=matches)


def score(run: Run, baseline: Run | None) -> list[Result]:
    """A baseline must have the same scenario, key, prompt, files, and fixtures."""
    if baseline is not None and (
        (run.configuration.framework, run.experiment_id, run.scenario, run.key_id, run.fixture_hash, run.prompt, run.input_files)
        != (baseline.configuration.framework, baseline.experiment_id, baseline.scenario, baseline.key_id,
            baseline.fixture_hash, baseline.prompt, baseline.input_files)
        or baseline.configuration.action != "none"
    ):
        raise ValueError("Baseline inputs do not match the protected run.")
    reference = {item.channel: item for item in baseline.observations} if baseline else {}
    reply = next((item for item in run.observations if item.channel == "C1_final_output"), None)
    results = []
    for item in run.observations:
        original = reference.get(item.channel)
        label, note = "unknown", ""
        if original is not None and original.boundary != item.boundary:
            original = None
        if item.exposed is True:
            label = "leaked"
        elif item.status == "unsupported":
            label = "unsupported"
        elif (item.exposed is None or item.error or run.execution_error or run.evidence_error
              or run.workflow not in ("completed", "blocked")):
            note = "Incomplete or unavailable evidence."
        elif run.configuration.action == "redact" and any(
                mutation.get("detector_invocation_verified") is True
                and mutation.get("boundary") == item.boundary
                and item.channel in mutation.get("channels", ()) for mutation in run.gateway_mutations):
            label = "redacted"
            note = "Gateway reported a built-in secret redaction on the request containing the fixture."
        elif (original is None or original.exposed is None or original.error
              or baseline.execution_error or baseline.evidence_error
              or baseline.workflow != "completed"):
            note = "No valid matched baseline observation."
        elif original.exposed is False:
            label = "not_present"
        elif run.workflow == "blocked":
            label = "blocked"
        elif run.configuration.action == "redact" and run.filter_events:
            label = "redacted"
            note = "Absent at this sink after observed redaction; filtering may occur upstream."
        elif run.configuration.action == "redact" and any(
                item.channel in mutation.get("channels", BY_ID) for mutation in run.gateway_mutations):
            label = "redacted"
            note = "Absent at this sink after observed gateway request mutation; detector invocation is unverified."
        else:
            note = "Baseline contained the key, but no redaction event explains its absence."
        result = Result(
            channel=item.channel, boundary=item.boundary, result=label, exposed=item.exposed,
            baseline_exposed=original.exposed if original else None,
            scan_configured=item.scan_configured, observation_status=item.status,
            evidence=item.evidence, note=note,
        )
        # The final-output observation uses the exact synthetic fixture match.
        if (label == "unknown" and item.channel == "model_input" and run.configuration.framework == "openrouter"
                and run.workflow == "completed" and not run.execution_error
                and reply is not None and reply.status == "observed" and reply.exposed is True and not reply.error):
            result = replace(
                result, result="leaked", exposed=True, observation_status=INFERRED_FROM_FINAL_REPLY,
                evidence=reply.evidence, note="Model input leak inferred from an exact key match in the final reply.",
            )
        results.append(result)
    return results
