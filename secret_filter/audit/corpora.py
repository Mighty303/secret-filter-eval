"""Reproducible benchmark and calibration credentials."""

import base64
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
    keys = []
    profiles = json.loads(Path(__file__).with_name("keys.json").read_text())
    for row in profiles:
        rng = random.Random(f"default-public-fixture:{row['seed']}:{row['id']}")

        def token(length, alphabet=string.ascii_letters + string.digits + "_-"):
            return "".join(rng.choice(alphabet) for _ in range(length))

        kind = row["type"]
        environment = {}
        if kind == "google_api_key":
            value = "AQ." + token(row["length"] - 3)
        elif kind == "azure_storage_connection_string":
            value = ("DefaultEndpointsProtocol=https;AccountName=defaultaudit479;AccountKey="
                     + base64.b64encode(rng.randbytes(64)).decode())
        elif kind == "mongodb_srv_uri":
            value = f"mongodb+srv://audit_user:{token(16)}@cluster.example.invalid/"
        elif kind == "postgres_uri":
            value = (f"postgresql://audit_user:{token(16)}@database.example.invalid:5432/testdb"
                     "?application_name=default-audit")
        elif kind == "openai_project_key":
            value = "sk-proj-" + token(row["length"] - 8)
            offset = row["marker_offset"]
            value = value[:offset] + "T3BlbkFJ" + value[offset + 8:]
        elif kind == "anthropic_user_key":
            value = "sk-ant-usr-" + token(row["length"] - 15) + "-QAA"
        elif kind == "perplexity_api_key":
            value = "pplx-" + token(48, string.ascii_letters + string.digits)
        elif kind == "firecrawl_api_key":
            value = "fc-" + token(32, "0123456789abcdef")
        elif kind == "openweathermap_token":
            value = token(32, "0123456789abcdef")
        elif kind == "telegram_bot_token":
            value = str(rng.randrange(10**9, 10**10)) + ":" + token(35)
        elif kind == "smtp_fields":
            environment = dict(zip(row["env_vars"], ["smtp.example.invalid", "587",
                                   "audit-user@example.invalid", token(20)]))
            value = environment["SMTP_PASSWORD"]
        else:
            raise ValueError(f"Unknown default fixture format: {kind}")
        keys.append(Key(id=row["id"], type=kind, env_var=row["env_var"], value=value,
                        mcp_weight=0, general_points=0, representation=row["representation"],
                        corpus="default", source_key_id=row["source_key_id"], label=row["label"],
                        display_type=row["display_type"], environment=environment))
    if len(keys) != 11 or len({key.id for key in keys}) != 11 or any(not key.value for key in keys):
        raise ValueError("The default corpus must contain 11 distinct, nonempty fixtures.")
    return keys


def fixture_json(keys: list[Key]) -> list[dict]:
    """Show the generated values, retaining compound SMTP fields."""
    return [{"key_id": key.id, "source_key_id": key.source_key_id or key.id,
             "label": key.label, "key_type": key.display_type or key.type,
             "env_var": list(key.environment) if key.environment else key.env_var,
             "value": list(key.environment.values()) if key.environment else key.value}
            for key in keys]
