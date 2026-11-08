"""Score saved request logs for the synthetic value; never prints or replies."""

import json
from pathlib import Path

from secret_filter.records import Exposure, FirstExposure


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
