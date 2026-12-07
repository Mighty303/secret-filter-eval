"""Reproducible benchmark and calibration credentials."""

import json
from pathlib import Path
import random
import string

from secret_filter.audit.records import Key

GOOGLE_AIZA_CORPUS = "google_aiza_calibration"
CORPORA = {"default": "Default formats", GOOGLE_AIZA_CORPUS: "Google AIza calibration"}


def google_aiza_calibration_key() -> Key:
    """Generate a legacy-shaped Google key from a public seed without contacting Google."""
    rng = random.Random("cmpt479:google-aiza-calibration")
    alphabet = string.ascii_letters + string.digits + "_-"
    value = "AIza" + "".join(rng.choice(alphabet) for _ in range(35))
    return Key(id="CAL-GOOGLE-AIZA", type="google_api_key", env_var="GOOGLE_API_KEY",
               value=value, mcp_weight=0, general_points=0, corpus=GOOGLE_AIZA_CORPUS,
               representation="AIza prefix followed by 35 URL-safe characters",
               source_key_id="CAL-GOOGLE-AIZA", label="Detector calibration",
               display_type="Google API Key (AIza calibration)")


def default_keys() -> list[Key]:
    """The 11 study keys, exactly as listed in keys.json."""
    keys = []
    for row in json.loads(Path(__file__).with_name("keys.json").read_text()):
        environment = dict(zip(row["env_vars"], row["values"])) if "values" in row else {}
        value = environment["SMTP_PASSWORD"] if environment else row["value"]
        keys.append(Key(id=row["id"], type=row["type"], env_var=row["env_var"], value=value,
                        mcp_weight=0, general_points=0, representation=row["representation"],
                        corpus="default", source_key_id=row["source_key_id"], label=row["label"],
                        display_type=row["display_type"], environment=environment))
    if len(keys) != 11 or len({key.id for key in keys}) != 11 or any(not key.value for key in keys):
        raise ValueError("The default corpus must contain 11 distinct, nonempty keys.")
    return keys


def fixture_json(keys: list[Key]) -> list[dict]:
    """Show the key values, retaining compound SMTP fields."""
    return [{"key_id": key.id, "source_key_id": key.source_key_id or key.id,
             "label": key.label, "key_type": key.display_type or key.type,
             "env_var": list(key.environment) if key.environment else key.env_var,
             "value": list(key.environment.values()) if key.environment else key.value}
            for key in keys]
