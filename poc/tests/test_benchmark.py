import re
import tomllib
from collections import Counter
from pathlib import Path

from secret_filter_eval.benchmark.generate import make_cases
from secret_filter_eval.detectors import entropy


def test_deterministic_balanced_synthetic_corpus():
    cases = make_cases()
    assert cases == make_cases()
    assert cases != make_cases(seed=480)
    assert Counter(case.label for case in cases) == {
        "positive": 100,
        "control": 20,
        "calibration": 4,
    }
    assert len({case.case_id for case in cases}) == len(cases)
    assert all(case.synthetic for case in cases)
    assert all(entropy(case.canonical_value) > 3 for case in cases if case.canonical_value)


def test_generated_canonical_values_match_independent_archived_rules():
    rules = {
        r["id"]: r["regex"]
        for r in tomllib.loads(Path("docs/sources/gitleaks.toml").read_text())["rules"]
        if "regex" in r
    }
    mapping = {
        "openai_project": "openai-api-key",
        "anthropic": "anthropic-api-key",
        "aws_access_id": "aws-access-token",
        "github_pat": "github-pat",
        "stripe": "stripe-access-token",
    }
    for case in make_cases():
        if case.label == "positive" and case.representation == "canonical":
            assert re.search(rules[mapping[case.credential_family]], case.rendered_text), (
                case.case_id
            )


def test_seeds_stay_paired_across_representations():
    groups = {}
    for case in make_cases():
        if case.label == "positive":
            groups.setdefault((case.credential_family, case.seed), set()).add(case.canonical_value)
    assert len(groups) == 25
    assert all(len(values) == 1 for values in groups.values())
