"""Configure LangChain filtering and record matches from its own detector."""

from typing import Literal

from secret_filter.records import FilterEvent, FilterSettings

FilterStrategy = Literal["block", "redact"]
API_KEY_PATTERN = r"sk-[a-zA-Z0-9]{32}"
FILTER_SOURCE = "https://docs.langchain.com/oss/python/langchain/guardrails#pii-detection"
REDACTION_PLACEHOLDER = "[REDACTED_API_KEY]"


def filter_settings(
    *, input_filter: bool = False, tool_filter: bool = False, strategy: FilterStrategy = "block",
) -> FilterSettings | None:
    """Describe the exact settings used by both the middleware and saved summary."""
    if strategy not in ("block", "redact"):
        raise ValueError("Filter strategy must be block or redact.")
    if not input_filter and not tool_filter:
        return None
    return FilterSettings(pii_type="api_key", detector=API_KEY_PATTERN, strategy=strategy,
                          apply_to_input=input_filter, apply_to_tool_results=tool_filter,
                          apply_to_output=False, source=FILTER_SOURCE)


def pii_middleware(*, on_matches=None, **arguments):
    """Construct PII middleware and observe matches using the caller's event format."""
    # File-only demos do not need LangChain installed.
    from langchain.agents.middleware import PIIMiddleware

    middleware = PIIMiddleware(**arguments)
    if on_matches is not None:
        detector = middleware.detector

        def observed_detector(content):
            matches = detector(content)
            if matches:
                on_matches([dict(match) for match in matches])
            return matches

        middleware.detector = observed_detector
    return [middleware]


def create_filters(
    *, input_filter: bool = False, tool_filter: bool = False, strategy: FilterStrategy = "block",
    events: list[FilterEvent] | None = None,
):
    settings = filter_settings(input_filter=input_filter, tool_filter=tool_filter, strategy=strategy)
    if settings is None:
        return []
    arguments = settings.to_dict()
    arguments.pop("source")
    return pii_middleware(**arguments, on_matches=None if events is None else
                          lambda matches: events.append(FilterEvent(strategy=strategy, matches=matches)))
