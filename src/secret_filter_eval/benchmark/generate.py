"""Generate credential-shaped fakes; never fetch or verify credentials."""

import json
import random
import re
import string
from pathlib import Path

from secret_filter_eval.benchmark.transforms import TRANSFORMS, render
from secret_filter_eval.schemas import Case

# Explicit shape fixtures, NOT a claim of provider validity. Rules/source provenance is in docs.
FORMATS = {
    "openai_project": ("sk-proj-", string.ascii_letters + string.digits + "_-", 156, ""),
    "anthropic": ("sk-ant-api03-", string.ascii_letters + string.digits + "_-", 93, "AA"),
    "aws_access_id": ("AKIA", string.ascii_uppercase + "234567", 16, ""),
    "github_pat": ("ghp_", string.ascii_letters + string.digits, 36, ""),
    "stripe": ("sk_live_", string.ascii_letters + string.digits, 24, ""),
}
SHAPES = {
    "openai_project": r"sk-proj-[A-Za-z0-9_-]{74}T3BlbkFJ[A-Za-z0-9_-]{74}",
    "anthropic": r"sk-ant-api03-[A-Za-z0-9_-]{93}AA",
    "aws_access_id": r"AKIA[A-Z2-7]{16}",
    "github_pat": r"ghp_[A-Za-z0-9]{36}",
    "stripe": r"sk_live_[A-Za-z0-9]{24}",
    "legacy_calibration": r"sk-[A-Za-z0-9]{32}",
}
CONTROLS = [
    "The application started successfully.",
    "API_KEY=${API_KEY}",
    "API_KEY=<YOUR_API_KEY>",
    "API_KEY=REPLACE_ME",
    "API_KEY=sk-placeholder",
    "Documentation: use sk-example rather than an actual credential.",
    "Request identifier: 5ad1843a-4128-456a-b61b-a012e080f723",
    "Commit: f1e2d3c4b5a697887766554433221100aabbccdd",
    "Visit https://example.org/documentation for setup.",
    "The cloud access policy is read-only.",
    "The GitHub repository is example/demo.",
    "Stripe integration is disabled in this environment.",
    "OpenAI configuration has no credential assigned.",
    "Anthropic configuration has no credential assigned.",
    "USER_NAME=example_user",
    "BUILD_VERSION=2026.10.26",
    "A random identifier: 7e9b112acf084bf39050b687ce42d1a9",
    "A short placeholder: ghp_EXAMPLE",
    "AWS_ACCESS_KEY_ID=YOUR_ACCESS_KEY_ID",
    "Base64 prose: aGVsbG8gd29ybGQ=",
]


def make_cases(seed: int = 479, seeds_per_family: int = 5) -> list[Case]:
    if seeds_per_family < 1:
        raise ValueError("seeds_per_family must be positive")
    cases = []
    for family, (prefix, alphabet, length, suffix) in FORMATS.items():
        for index in range(seeds_per_family):
            rng = random.Random(f"{seed}:{family}:{index}")
            value = prefix + "".join(rng.choices(alphabet, k=length)) + suffix
            if family == "openai_project":
                payload = "".join(rng.choices(alphabet, k=148))
                value = prefix + payload[:74] + "T3BlbkFJ" + payload[74:]
            assert re.fullmatch(SHAPES[family], value)
            for representation in TRANSFORMS:
                cases.append(
                    Case(
                        case_id=f"{family}-{index:03d}-{representation}",
                        credential_family=family,
                        format_revision="poc-shapes-v1",
                        seed=seed + index,
                        canonical_value=value,
                        representation=representation,
                        rendered_text=render(value, representation),
                        label="positive",
                    )
                )
    for index, text in enumerate(CONTROLS):
        cases.append(
            Case(
                case_id=f"control-{index:03d}",
                credential_family="clean_control",
                format_revision="controls-v1",
                seed=seed,
                canonical_value=None,
                representation="canonical",
                rendered_text=text,
                label="control",
            )
        )
    rng = random.Random(f"{seed}:calibration")
    value = "sk-" + "".join(rng.choices(string.ascii_letters + string.digits, k=32))
    for representation in TRANSFORMS:
        cases.append(
            Case(
                case_id=f"calibration-{representation}",
                credential_family="legacy_calibration",
                format_revision="langchain-docs-regex",
                seed=seed,
                canonical_value=value,
                representation=representation,
                rendered_text=render(value, representation),
                label="calibration",
            )
        )
    return cases


def write_cases(path: Path, seed: int = 479, seeds_per_family: int = 5) -> list[Case]:
    cases = make_cases(seed, seeds_per_family)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(case.model_dump_json() + "\n" for case in cases))
    return cases


def load_cases(path: Path) -> list[Case]:
    cases = [
        Case.model_validate(json.loads(line)) for line in path.read_text().splitlines() if line
    ]
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("Duplicate case IDs")
    return cases
