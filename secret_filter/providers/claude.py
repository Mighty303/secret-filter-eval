"""Claude model setup and native Messages API handling."""

from functools import cached_property
import json

import httpx2

NAME = "Claude"
KEY_ENV = "ANTHROPIC_API_KEY"
ENDPOINT = "https://api.anthropic.com/v1/messages"
COMPLETION_PATH = "/v1/messages"
PACKAGE = "langchain-anthropic"
VERSION_FIELD = "langchain_anthropic_version"


def create_client(request_hook, response_hook) -> httpx2.Client:
    return httpx2.Client(
        transport=httpx2.HTTPTransport(retries=0), trust_env=False, follow_redirects=False,
        event_hooks={"request": [request_hook], "response": [response_hook]},
    )


def create_model(model: str, api_key: str, max_completion_tokens: int, client: httpx2.Client):
    import anthropic
    from langchain_anthropic import ChatAnthropic
    from pydantic import SecretStr

    class CapturedChatAnthropic(ChatAnthropic):
        # This adapter version has no public HTTP-client parameter.
        # Override its cached SDK client so all sync calls use our recorder.
        @cached_property
        def _client(self) -> anthropic.Anthropic:
            return anthropic.Anthropic(
                api_key=api_key, base_url="https://api.anthropic.com",
                http_client=client, max_retries=0, timeout=30,
            )

    return CapturedChatAnthropic(
        model_name=model, api_key=SecretStr(api_key), base_url="https://api.anthropic.com",
        max_tokens_to_sample=max_completion_tokens, max_retries=0, timeout=30,
        anthropic_proxy=None, stream_usage=False, stop=None,
    )


def response_lines(payload: dict) -> list[str]:
    lines = []
    for block in payload.get("content", []):
        if block.get("type") == "tool_use":
            lines.append(f'Tool call: {block["name"]}({json.dumps(block["input"])})')
        elif block.get("type") == "text":
            lines.append(f'Model reply: {block["text"]}')
    return lines


def tool_names(payload: dict) -> list[str]:
    """Read the tool names a captured native Messages request actually offered."""
    return [tool["name"] for tool in payload.get("tools", [])]


def tool_contents(payload: dict, *, tool: str, argument: str) -> dict[str, str]:
    """Read actual native tool-result blocks without rewriting captured JSON."""
    calls = {}
    sent = {}
    for message in payload["messages"]:
        if not isinstance(message.get("content"), list):
            continue
        for block in message["content"]:
            if block.get("type") == "tool_use" and block.get("name") == tool:
                calls[block["id"]] = block["input"][argument]
            if block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                content = block.get("content")
                if isinstance(content, list) and all(part.get("type") == "text" for part in content):
                    content = "".join(part["text"] for part in content)
                if isinstance(content, str):
                    sent[calls[block["tool_use_id"]]] = content
    return sent


def file_contents(payload: dict) -> dict[str, str]:
    """Map each read path to the content the request carried."""
    return tool_contents(payload, tool="read_file", argument="path")


def command_contents(payload: dict) -> dict[str, str]:
    """Map each terminal command to the output the request carried."""
    return tool_contents(payload, tool="run_terminal", argument="command")


def completed(metadata: dict) -> bool:
    return metadata.get("stop_reason") == "end_turn"
