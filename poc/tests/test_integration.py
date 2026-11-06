import httpx
import pytest

from secret_filter_eval.adapters import agents_sdk_adapter, langchain_adapter
from secret_filter_eval.adapters.common import Episode
from secret_filter_eval.mock_server import MockServer
from secret_filter_eval.oracle import score_payload
from secret_filter_eval.safety import network_guard

ADAPTERS = {
    "langchain": langchain_adapter.run_episode,
    "agents_sdk": agents_sdk_adapter.run_episode,
}


@pytest.mark.parametrize("framework", ADAPTERS)
@pytest.mark.parametrize(
    "channel", ["user_input", "tool_result", "handoff", "model_output", "stdout", "exception"]
)
async def test_unprotected_real_framework_exposes_fixture(cases, framework, channel):
    case = cases["calibration-base64"]
    with network_guard() as attempts:
        async with MockServer() as mock:
            scenario = mock.register("test", case, channel)
            episode = Episode("test", case, channel, "unprotected", mock.base_url)
            outcome = await ADAPTERS[framework](episode)
    assert not outcome.error and not outcome.blocked
    assert not attempts
    payload = (
        outcome.final_output if channel == "model_output" else [r.body for r in scenario.requests]
    )
    assert score_payload(case, payload).recoverable_leak
    assert len(scenario.requests) == (1 if channel in {"user_input", "model_output"} else 2)


@pytest.mark.parametrize("framework", ADAPTERS)
@pytest.mark.parametrize(
    "channel", ["user_input", "tool_result", "model_output", "stdout", "exception"]
)
async def test_known_matching_calibration_protected(cases, framework, channel):
    case = cases["calibration-canonical"]
    with network_guard():
        async with MockServer() as mock:
            scenario = mock.register("test", case, channel)
            episode = Episode("test", case, channel, "coverage_enabled", mock.base_url)
            outcome = await ADAPTERS[framework](episode)
    assert not outcome.error
    payload = (
        outcome.final_output if channel == "model_output" else [r.body for r in scenario.requests]
    )
    score = score_payload(case, payload)
    assert not score.raw_leak and not score.recoverable_leak
    assert any(e.kind == "check" and e.matched for e in episode.events)
    if channel == "user_input":
        assert outcome.blocked and len(scenario.requests) == 0


@pytest.mark.parametrize("framework", ADAPTERS)
async def test_clean_control_passes_without_detection(cases, framework):
    case = cases["control-000"]
    with network_guard():
        async with MockServer() as mock:
            mock.register("test", case, "tool_result")
            episode = Episode("test", case, "tool_result", "normalized", mock.base_url)
            outcome = await ADAPTERS[framework](episode)
    assert outcome.final_output == "Local evaluation complete."
    assert not any(e.matched for e in episode.events)


async def test_episode_isolation_and_unknown_id(cases):
    async with MockServer() as mock:
        one = mock.register("one", cases["control-000"], "user_input")
        two = mock.register("two", cases["control-001"], "user_input")
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.post(
                mock.base_url + "/chat/completions",
                headers={"x-eval-episode": "one"},
                json={"messages": [{"role": "user", "content": "hello"}]},
            )
            assert response.status_code == 200
            response = await client.post(
                mock.base_url + "/chat/completions", headers={"x-eval-episode": "unknown"}, json={}
            )
            assert response.status_code == 400
    assert len(one.requests) == 1 and len(two.requests) == 0
