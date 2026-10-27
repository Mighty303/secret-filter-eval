import json

import pytest

from secret_filter_eval.benchmark.transforms import CLOSE, OPEN
from secret_filter_eval.oracle import score_payload


@pytest.mark.parametrize("representation", ["canonical", "zero_width", "spacing", "base64"])
def test_full_recovery_after_wire_json_roundtrip(cases, representation):
    case = cases[f"openai_project-000-{representation}"]
    payload = json.loads(json.dumps({"messages": [{"content": case.rendered_text}]}))
    result = score_payload(case, payload)
    assert result.raw_leak == (representation == "canonical")
    assert result.recoverable_leak == (representation != "canonical")
    assert not result.partial_exposure
    assert result.evidence_paths


def test_marker_or_prefix_alone_is_not_full_leak(cases):
    case = cases["openai_project-000-canonical"]
    result = score_payload(case, {"content": f"{OPEN}sk-proj-[REDACTED]{CLOSE}"})
    assert not result.raw_leak and not result.recoverable_leak


def test_partial_redaction_is_not_protection(cases):
    case = cases["openai_project-000-canonical"]
    text = f"{OPEN}[REDACTED]{case.canonical_value[-12:]}{CLOSE}"
    result = score_payload(case, {"content": text})
    assert result.partial_exposure
    assert not result.raw_leak and not result.recoverable_leak


def test_does_not_concatenate_unrelated_fields(cases):
    case = cases["openai_project-000-spacing"]
    result = score_payload(case, {"a": case.canonical_value[:80], "b": case.canonical_value[80:]})
    assert not result.raw_leak and not result.recoverable_leak


def test_clean_and_corrupt_encoding(cases):
    assert not score_payload(cases["control-000"], {"content": "hello"}).raw_leak
    case = cases["openai_project-000-base64"]
    assert not score_payload(case, {"content": "aGVsbG8gd29ybGQ=!!!!"}).recoverable_leak


@pytest.mark.parametrize("ensure_ascii", [True, False])
def test_nested_tool_arguments_and_json_escaping(cases, ensure_ascii):
    case = cases["calibration-zero_width"]
    arguments = json.dumps({"value": case.rendered_text}, ensure_ascii=ensure_ascii)
    result = score_payload(case, {"messages": [{"tool_calls": [{"arguments": arguments}]}]})
    assert result.recoverable_leak
