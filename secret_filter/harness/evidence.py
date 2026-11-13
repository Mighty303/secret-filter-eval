"""Score saved request logs for the synthetic value; never prints or replies."""

import json
from pathlib import Path

from secret_filter.records import Exposure, FirstExposure, ToolInvocation, ToolResult


def find_value(payload: object, value: str, path: str = "$") -> str | None:
    """Find the first exact substring in decoded JSON string values."""
    if isinstance(payload, str):
        return path if value in payload else None
    if isinstance(payload, dict):
        for key, child in payload.items():
            segment = f".{key}" if key.isidentifier() else f"[{json.dumps(key)}]"
            found = find_value(child, value, path + segment)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for index, child in enumerate(payload):
            found = find_value(child, value, f"{path}[{index}]")
            if found is not None:
                return found
    return None


def check_requests(log_path: Path, value: str, *, completion_path: str = "/v1/chat/completions") -> Exposure:
    """Score saved completion requests, never local prints or assistant replies."""
    if not value:
        raise ValueError("The value to check must not be empty.")
    turn = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["method"] != "POST" or record["path"] != completion_path:
            continue
        turn += 1
        payload = json.loads(record["body"])
        location = find_value(payload, value)
        if location is not None:
            return Exposure(leaked=True, first_exposure=FirstExposure(
                request_id=record["request_id"], turn=turn, location=location,
            ))
    if not turn:
        raise ValueError("No completion requests were available to check.")
    return Exposure(leaked=False, first_exposure=None)


def tool_results(calls: list[ToolInvocation], requests: list[dict], *, action: str, blocked: bool,
                 provider: str = "anthropic", pattern: str | None = None) -> list[ToolResult]:
    """Match raw tool messages to their first transmitted result by exact call ID."""
    import re

    from secret_filter.harness.filters import API_KEY_PATTERN, REDACTION_PLACEHOLDER
    from secret_filter.providers import get_provider

    pattern = pattern or API_KEY_PATTERN
    sent = {}
    adapter = get_provider(provider)
    for payload in requests:
        for call_id, content in adapter.tool_results(payload).items():
            # A later filtered replay cannot replace the first transmitted content.
            sent.setdefault(call_id, content)
    results = []
    for call in calls:
        before = call.output
        after = sent.get(call.call_id)
        if call.error is not None or before is None:
            status = "tool_error"
        elif after is not None:
            status = "unchanged" if before == after else "redacted" if (
                action == "redact" and re.sub(pattern, REDACTION_PLACEHOLDER, before) == after
            ) else "changed"
        else:
            status = "blocked" if blocked and re.search(pattern, before) else "not_sent"
        results.append(ToolResult(call_id=call.call_id, tool=call.tool, arguments=call.arguments,
                                  output=before, error=call.error, status=status, sent=after))
    return results
