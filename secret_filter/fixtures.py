"""Shared synthetic values, loaded from an optional per-run fixture snapshot."""

import hashlib
import os
from pathlib import Path
import re

from secret_filter.harness.filters import API_KEY_PATTERN

FIXTURE_FILE_ENV = "SECRET_FILTER_FIXTURE_FILE"
DEFAULT_VALUES = {"DEMO_API_KEY": "synthetic_demo_value",
                  "CALIBRATION_API_KEY": "sk-" + "0123456789abcdef" * 2}


def parse_fixture_env(text: str) -> dict[str, str]:
    """Read two literal KEY=value entries, without shell or dotenv expansion."""
    if not isinstance(text, str) or len(text.encode("utf-8")) > 4096:
        raise ValueError("Fixture .env must be text up to 4096 bytes.")
    values = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or key not in DEFAULT_VALUES or key in values:
            raise ValueError("Use each fixture name exactly once: DEMO_API_KEY and CALIBRATION_API_KEY.")
        if not value or len(value) > 256 or any(ord(char) < 33 or ord(char) > 126 for char in value):
            raise ValueError("Fixture values must be 1-256 printable ASCII characters without spaces.")
        values[key] = value
    if values.keys() != DEFAULT_VALUES.keys():
        raise ValueError("Include both DEMO_API_KEY and CALIBRATION_API_KEY.")
    if re.fullmatch(API_KEY_PATTERN, values["CALIBRATION_API_KEY"]) is None:
        raise ValueError("CALIBRATION_API_KEY must match sk- followed by 32 letters or digits.")
    return values


def fixture_env(values: dict[str, str] | None = None) -> str:
    values = DEFAULT_VALUES if values is None else values
    return "# Synthetic fixture values; never issued by a provider.\n" + "".join(
        f"{key}={values[key]}\n" for key in DEFAULT_VALUES
    )


def fixture_id(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


_file = os.environ.get(FIXTURE_FILE_ENV)
_values = parse_fixture_env(Path(_file).read_text(encoding="utf-8")) if _file else dict(DEFAULT_VALUES)
DEMO_VALUE = _values["DEMO_API_KEY"]
CALIBRATION_VALUE = _values["CALIBRATION_API_KEY"]
