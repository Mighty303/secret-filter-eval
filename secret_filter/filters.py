"""Configure LangChain filtering and record matches from its own detector."""

from typing import Any, Literal

FilterStrategy = Literal["block", "redact"]
API_KEY_PATTERN = r"sk-[a-zA-Z0-9]{32}"
FILTER_SOURCE = "https://docs.langchain.com/oss/python/langchain/guardrails#pii-detection"
REDACTION_PLACEHOLDER = "[REDACTED_API_KEY]"


def filter_settings(
    *, input_filter: bool = False, tool_filter: bool = False, strategy: FilterStrategy = "block",
) -> dict[str, Any] | None:
    """Describe the exact settings used by both the middleware and saved summary."""
    if strategy not in ("block", "redact"):
        raise ValueError("Filter strategy must be block or redact.")
    if not input_filter and not tool_filter:
        return None
    return {"pii_type": "api_key", "detector": API_KEY_PATTERN, "strategy": strategy,
            "apply_to_input": input_filter, "apply_to_tool_results": tool_filter,
            "apply_to_output": False, "source": FILTER_SOURCE}


def create_filters(
    *, input_filter: bool = False, tool_filter: bool = False, strategy: FilterStrategy = "block",
    events: list[dict] | None = None,
):
    """Create middleware; observe its matches without changing matching or handling."""
    settings = filter_settings(input_filter=input_filter, tool_filter=tool_filter, strategy=strategy)
    if settings is None:
        return []
    # File-only demos do not need LangChain installed.
    from langchain.agents.middleware import PIIMiddleware

    settings.pop("source")
    middleware = PIIMiddleware(**settings)
    if events is not None:
        detector = middleware.detector

        def observed_detector(content):
            matches = detector(content)
            if matches:
                events.append({"strategy": strategy, "matches": [dict(match) for match in matches]})
            return matches

        middleware.detector = observed_detector
    return [middleware]
