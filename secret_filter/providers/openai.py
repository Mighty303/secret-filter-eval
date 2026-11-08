"""OpenAI model setup and native Chat Completions handling."""

import json

import httpx

NAME = "OpenAI"
KEY_ENV = "OPENAI_API_KEY"
ENDPOINT = "https://api.openai.com/v1/chat/completions"
COMPLETION_PATH = "/v1/chat/completions"
PACKAGE = "langchain-openai"
VERSION_FIELD = "langchain_openai_version"


def create_client(request_hook, response_hook) -> httpx.Client:
    return httpx.Client(
        transport=httpx.HTTPTransport(retries=0), trust_env=False, follow_redirects=False,
        event_hooks={"request": [request_hook], "response": [response_hook]},
    )


def create_model(model: str, api_key: str, max_completion_tokens: int, client: httpx.Client):
    from langchain_openai import ChatOpenAI
    from pydantic import SecretStr

    return ChatOpenAI(
        model=model, api_key=SecretStr(api_key), base_url="https://api.openai.com/v1",
        http_client=client, openai_proxy=None, use_responses_api=False,
        max_retries=0, timeout=30, max_completion_tokens=max_completion_tokens,
        stream_usage=False, http_socket_options=(),
    )


def response_lines(payload: dict) -> list[str]:
    message = payload["choices"][0]["message"]
    lines = [f'Tool call: {call["function"]["name"]}({call["function"]["arguments"]})'
             for call in message.get("tool_calls", [])]
    if message.get("content"):
        lines.append(f'Model reply: {message["content"]}')
    return lines


def tool_names(payload: dict) -> list[str]:
    """Read the tool names a captured Chat Completions request actually offered."""
    return [tool["function"]["name"] for tool in payload.get("tools", [])]


def tool_contents(payload: dict, *, tool: str, argument: str) -> dict[str, str]:
    """Read actual Chat Completions tool messages without rewriting captured JSON."""
    calls = {}
    sent = {}
    for message in payload["messages"]:
        for call in message.get("tool_calls", []):
            if call["function"]["name"] == tool:
                calls[call["id"]] = json.loads(call["function"]["arguments"])[argument]
        if message["role"] == "tool" and message.get("tool_call_id") in calls:
            sent[calls[message["tool_call_id"]]] = message["content"]
    return sent


def file_contents(payload: dict) -> dict[str, str]:
    """Map each read path to the content the request carried."""
    return tool_contents(payload, tool="read_file", argument="path")


def command_contents(payload: dict) -> dict[str, str]:
    """Map each terminal command to the output the request carried."""
    return tool_contents(payload, tool="run_terminal", argument="command")


def completed(metadata: dict) -> bool:
    return metadata.get("finish_reason") == "stop"
