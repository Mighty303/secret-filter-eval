"""Load declared configurations and inspect the installed middleware's defaults."""

from importlib.metadata import version
import hashlib
import inspect
import json
from pathlib import Path

from secret_filter.audit.records import Configuration, Key
from secret_filter.harness.filters import pii_middleware
from secret_filter.records import FilterSettings

DIRECTORY = Path(__file__).parent


def load_keys(corpus: str = "default") -> list[Key]:
    from secret_filter.audit.corpora import GOOGLE_AIZA_CORPUS, default_keys, google_aiza_calibration_key

    if corpus == "default":
        return default_keys()
    if corpus == GOOGLE_AIZA_CORPUS:
        return [google_aiza_calibration_key()]
    raise ValueError("Choose an available key corpus.")


def configurations(framework: str = "langchain") -> list[Configuration]:
    if framework == "pydanticai":
        from secret_filter.audit.pydanticai import configurations as pydantic_configurations

        return pydantic_configurations()
    if framework != "langchain":
        return []
    result = [Configuration.from_dict(row)
              for row in json.loads((DIRECTORY / "configurations.json").read_text())]
    if len({item.id for item in result}) != len(result):
        raise ValueError("Configuration IDs must be distinct.")
    for item in result:
        if item.framework != "langchain" or item.detector_origin not in (
                "default_absent", "custom_documentation_regex", "project_google_regex"):
            raise ValueError("This adapter implements LangChain default absence and explicit calibrations only.")
        if (item.detector is None) != (item.detector_origin == "default_absent"):
            raise ValueError("Absent default protection cannot declare a detector.")
    return result


def filter_settings(configuration: Configuration) -> FilterSettings | None:
    """The saved description of a configuration's middleware; None when it has no detector."""
    if configuration.detector is None:
        return None
    return FilterSettings(
        pii_type="api_key", detector=configuration.detector, strategy=configuration.action,
        apply_to_input=configuration.apply_to_input, apply_to_output=configuration.apply_to_output,
        apply_to_tool_results=configuration.apply_to_tool_results, source=configuration.source)


def middleware(configuration: Configuration, events: list[dict]) -> list:
    if configuration.detector is None:
        return []
    return pii_middleware(
        pii_type="api_key", detector=configuration.detector, strategy=configuration.action,
        apply_to_input=configuration.apply_to_input,
        apply_to_output=configuration.apply_to_output,
        apply_to_tool_results=configuration.apply_to_tool_results,
        on_matches=lambda matches: events.append({"matches": matches}),
    )


def audit_configuration(configuration: Configuration, google: Key) -> dict:
    """Record runtime evidence instead of assuming Google detection is universal."""
    if configuration.framework == "pydanticai":
        from secret_filter.audit.pydanticai import audit_configuration as audit_pydantic

        return audit_pydantic(configuration, google)

    from langchain.agents.middleware import PIIMiddleware

    try:
        PIIMiddleware("api_key")
        default_error = None
    except ValueError as error:
        default_error = str(error)
    instances = middleware(configuration, [])
    probe = bool(instances and instances[0].detector(google.value))
    return {**configuration.to_dict(), "langchain_version": version("langchain"),
            "middleware_source_sha256": hashlib.sha256(Path(inspect.getfile(PIIMiddleware)).read_bytes()).hexdigest(),
            "builtin_api_key_initialization_error": default_error,
            "middleware_constructor": str(inspect.signature(PIIMiddleware)),
            "google_probe_detected": probe,
            "default_detector_study_eligible": configuration.detector_origin == "framework_default",
            "rq1_channel_isolation_eligible": probe,
            "note_on_probe": "Direct configured-detector probe; agent-run exposure is scored separately."}
