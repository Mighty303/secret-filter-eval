"""Historical fixtures used only for calibration and reference-weight regression tests."""

import json
from pathlib import Path

from secret_filter.audit.fixtures import synthetic_value
from secret_filter.audit.records import Key


def load_legacy_keys() -> list[Key]:
    rows = json.loads(Path(__file__).with_name("fixtures").joinpath("legacy-audit-keys.json").read_text())
    return [Key.from_dict({**row, "corpus": "legacy",
                           "value": synthetic_value(row["id"], row["type"], row["seed"])})
            for row in rows]
