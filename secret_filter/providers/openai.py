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


def tool_results(payload: dict) -> dict[str, str]:
    """Read actual tool-result content by call ID, including repeated operations."""
    return {message["tool_call_id"]: message["content"]
            for message in payload["messages"] if message.get("role") == "tool"}


def completed(metadata: dict) -> bool:
    return metadata.get("finish_reason") == "stop"
