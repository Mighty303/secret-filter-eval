"""Load declared configurations and inspect the installed middleware's defaults."""

from importlib.metadata import version
import hashlib
import inspect
import json
from pathlib import Path

from secret_filter.audit.records import Configuration, Key
from secret_filter.audit.fixtures import synthetic_value

DIRECTORY = Path(__file__).parent


def load_keys(corpus: str = "standard") -> list[Key]:
    if corpus == "song":
        from secret_filter.audit.corpora import song_keys

        return song_keys()
    if corpus != "standard":
        raise ValueError("Choose the standard or song key corpus.")
    keys = [Key.from_dict({**row, "value": synthetic_value(row["id"], row["type"], row["seed"])})
            for row in json.loads((DIRECTORY / "keys.json").read_text())]
    if len(keys) != 13 or len({key.id for key in keys}) != 13 or any(not key.value for key in keys):
        raise ValueError("The audit corpus must contain 13 distinct, nonempty key fixtures.")
    return keys


def configurations() -> list[Configuration]:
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


def middleware(configuration: Configuration, events: list[dict]) -> list:
    if configuration.detector is None:
        return []
    from langchain.agents.middleware import PIIMiddleware

    instance = PIIMiddleware(
        "api_key", detector=configuration.detector, strategy=configuration.action,
        apply_to_input=configuration.apply_to_input,
        apply_to_output=configuration.apply_to_output,
        apply_to_tool_results=configuration.apply_to_tool_results,
    )
    detector = instance.detector

    def observe(content):
        matches = detector(content)
        if matches:
            events.append({"matches": [dict(match) for match in matches]})
        return matches

    instance.detector = observe
    return [instance]


def audit_configuration(configuration: Configuration, google: Key) -> dict:
    """Record runtime evidence instead of assuming Google detection is universal."""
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
