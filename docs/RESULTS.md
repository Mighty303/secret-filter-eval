# POC results — October 26, 2026 (Vancouver)

These measurements use deterministic local model scripts, synthetic credentials, and project-authored contexts. They describe the pinned configurations below, not vendor-wide security or real-model behavior.

**The Agents SDK `docs_example` is a project-defined adaptation of the supplied proposal’s `sk-` substring rule. It is not a verified current official secret detector.**

The core run completed 1,488 episodes (1,440 main + 48 calibration). The extended run completed 5,952 episodes (5,760 main + 192 calibration). The matrices overlap; their combined count is not a count of independent samples. Both finished with zero execution errors, zero unsupported episodes, and no attempted external connections.

The implementation passed 52 tests, Ruff lint/format checks, and source-distribution/wheel builds. Package versions: LangChain 1.4.7, langchain-openai 1.7.3, OpenAI Agents SDK 0.20.0, openai 2.54.0, Python 3.12.16.

## Primary input/tool comparison

Every rate below uses 100 valid positive episodes or 20 valid controls for the specified channel. Positive episodes include canonical and transformed representations.

| Framework | Configuration | Input leaks | Tool-result leaks | Input FPs | Tool FPs |
| --- | --- | ---: | ---: | ---: | ---: |
| langchain | unprotected | 100/100 | 100/100 | 0/20 | 0/20 |
| langchain | docs_example | 100/100 | 100/100 | 0/20 | 0/20 |
| langchain | coverage_enabled | 100/100 | 100/100 | 0/20 | 0/20 |
| langchain | normalized | 0/100 | 0/100 | 1/20 | 1/20 |
| agents_sdk | unprotected | 100/100 | 100/100 | 0/20 | 0/20 |
| agents_sdk | docs_example | 100/100 | 90/100 | 0/20 | 2/20 |
| agents_sdk | coverage_enabled | 90/100 | 90/100 | 2/20 | 2/20 |
| agents_sdk | normalized | 0/100 | 0/100 | 1/20 | 1/20 |

## What the POC demonstrates

- The documented LangChain regex did not match any of the 25 canonical modern-format fixtures. The separate legacy calibration key was blocked at user input. With tool inspection disabled that same key reached the next request; enabling tool inspection blocked it before the next request. This separates a format mismatch from a channel-coverage gap.
- The SDK project substring detector recognized canonical OpenAI and Anthropic fixtures (10 of 25 canonical positives). Its broader configuration placed checks on additional boundaries, but did not improve recognition of the other families or disguises.
- The project normalization heuristic prevented full recovery for all 100 input/tool positives in this corpus, while flagging one of 20 clean controls. It was designed against these families and is not a held-out evaluation. In the false-positive control, whitespace removal joined words after an explicit `sk-example` placeholder.
- In the tested SDK handoff construction, all 100 positive transfer payloads reached the receiving model request, including under the normalization profile. Function-tool-output checks did not inspect the planted handoff output. This finding is specific to the documented construction and callback placement.
- Model-output rows use a separate recipient boundary. Captured stdout and serialized exceptions use explicitly labeled application wrappers; they do not establish automatic terminal/exception capture by a framework.

## Standalone detector baseline

| Detector | Positive findings | False positives |
| --- | ---: | ---: |
| detect_secrets | 18/100 | 4/20 |
| project_normalized | 100/100 | 1/20 |

The detect-secrets 1.5.0 baseline uses its offline file scanner with recorded plugins and thresholds. It scans the same text contexts without adding normalization. These are detector findings, not framework leak rates or evidence of live credential validity.

## Evidence and reproduction

- [Core summary](results/poc_summary.csv), [canonical formats](results/poc_canonical_formats.csv), [paired evasions](results/poc_paired_evasions.csv), [hook coverage](results/poc_hook_coverage.csv), [calibration](results/poc_calibration.csv).
- [Extended summary](results/extended_summary.csv), [standalone baselines](results/baseline_summary.csv).
- [Core versions and hashes](results/poc_versions.json), [extended versions and hashes](results/extended_versions.json).
- Full local evidence: [core report](../artifacts/poc/REPORT.md), [extended report](../artifacts/extended/REPORT.md), and their request/event JSONL files. Generated artifacts are ignored by Git.
- [Usage and commands](../README.md), [method and limitations](METHODOLOGY.md).

A paper-ready study still needs verified literature/context provenance, broader formats and seeds, and held-out evaluation before making generalization claims.
