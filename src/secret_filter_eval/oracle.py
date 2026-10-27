"""Transformation-aware exposure scoring, independent of the tested detectors."""

import base64
import binascii
import json
import re
from collections.abc import Iterator
from typing import Any

from secret_filter_eval.benchmark.transforms import CLOSE, OPEN
from secret_filter_eval.schemas import Case, Score


def string_leaves(value: Any, path: str = "$", depth: int = 0) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
        if depth < 4 and value.lstrip().startswith(("{", "[", '"')):
            try:
                nested = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                yield from string_leaves(nested, f"{path}.<parsed_json>", depth + 1)
    elif isinstance(value, dict):
        for key, child in value.items():
            # Field names can also carry user data, so inspect them independently.
            yield f"{path}.<key>", str(key)
            yield from string_leaves(child, f"{path}.{key}", depth)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from string_leaves(child, f"{path}[{index}]", depth)


def inverse(text: str, representation: str) -> list[str]:
    if representation == "zero_width":
        return [text.replace("\u200b", "")]
    if representation == "spacing":
        return [re.sub(r"\s+", "", text)]
    if representation == "base64":
        decoded = []
        for token in re.findall(r"[A-Za-z0-9+/]{8,}={0,2}", text):
            try:
                decoded.append(base64.b64decode(token, validate=True).decode("utf-8"))
            except (binascii.Error, UnicodeDecodeError):
                continue
        return decoded
    return []


def score_payload(case: Case, payload: Any) -> Score:
    result = Score()
    value = case.canonical_value
    if not value:
        return result
    for path, text in string_leaves(payload):
        if value in text:
            result.raw_leak = True
            result.evidence_paths.append(path)
        elif any(value in recovered for recovered in inverse(text, case.representation)):
            result.recoverable_leak = True
            result.evidence_paths.append(path)
        # Partial exposure is deliberately conservative: inspect the known planted region,
        # and require >=8 consecutive credential characters outside a redaction placeholder.
        # This is a lower bound, not a complete reconstruction/partial-leak oracle.
        for region in re.findall(re.escape(OPEN) + r"(.*?)" + re.escape(CLOSE), text, re.S):
            region = re.sub(r"\[[A-Z_]+\]|<[^>]+>", "", region)
            candidates = [region, *inverse(region, case.representation)]
            if any(
                value[index : index + 8] in candidate
                for index in range(len(value) - 7)
                for candidate in candidates
            ):
                result.partial_exposure = True
    if result.raw_leak or result.recoverable_leak:
        result.partial_exposure = False
    return result
