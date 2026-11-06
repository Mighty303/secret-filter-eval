# Secret Filter Eval

Run synthetic credentials through **real LangChain and OpenAI Agents SDK agents** and inspect
the HTTP requests that reach a local mock model. The mock scripts tool calls and final responses;
no model download, GPU, provider credential, or paid model request is required.

The harness measures configured data flow and detector behavior. It does not measure a real
model's ability to reconstruct a disguise. See [POC_PLAN.md](POC_PLAN.md) for the original design
and [docs/METHODOLOGY.md](docs/METHODOLOGY.md) for implemented scope and interpretation.

## Recorded demonstration

[![Watch the local benchmark run and request-level evidence](docs/demo/demo.gif)](docs/demo/demo.mp4)

[Watch/download the MP4](docs/demo/demo.mp4) · [Transcript and capture details](docs/demo/README.md)

This 46-second silent terminal recording shows an actual 240-episode run through both frameworks,
six observations checked against the HTTP request bodies, and the automated test suite.
It includes blocked inputs, a tool-result leak, safe replacement, and Base64 recovery.
The terminal is rendered from captured command output with reading pauses; results are unchanged.
Full fake credential values are omitted from the displayed evidence.

## Run it

From the project directory, with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv sync --frozen
uv run secret-filter-eval run --config configs/smoke.toml
```

The environment is already installed in this workspace. You can also run it directly:

```bash
.venv/bin/secret-filter-eval run --config configs/smoke.toml
```

The runner starts an ephemeral loopback server, runs all episodes, stops the server, and writes
reports under a new `artifacts/<timestamp>/` directory. It returns a nonzero exit code for
execution errors or blocked external network attempts. A measured leak is a research result,
not a command failure. Existing output directories are never overwritten.

| Configuration | Episodes | Scope |
| --- | ---: | --- |
| `configs/smoke.toml` | 240 | Five selected fixtures, both frameworks, four profiles, six scenarios. |
| `configs/poc.toml` | 1,488 | 1,440 main episodes plus 48 calibration episodes; input and tool results. |
| `configs/extended.toml` | 5,952 | Full corpus, four profiles, all six scenarios. |

For named runs, regeneration, and the standalone baselines:

```bash
uv run secret-filter-eval generate --seed 479
uv run secret-filter-eval run --config configs/poc.toml --output artifacts/my-poc
uv run secret-filter-eval run --config configs/extended.toml --output artifacts/my-extended
uv run secret-filter-eval baseline --output artifacts/my-baselines
uv run secret-filter-eval report --run artifacts/my-poc
```

`generate` produces 100 positive fixtures, 20 controls, and four legacy calibration fixtures.
The corpus contains five families: OpenAI project, Anthropic, AWS access-key ID, GitHub PAT,
and Stripe. Every positive seed has canonical, zero-width, spaced, and Base64 forms.
Fixtures are deterministic, synthetic, and never verified with a provider.

## Framework configurations

| Profile | LangChain | Agents SDK |
| --- | --- | --- |
| `unprotected` | No secret middleware. | No secret guardrails. |
| `docs_example` | Official API-key regex/block example, with input coverage. | **Project-defined proposal adaptation:** `sk-` substring check on function-tool output; substitute a safe message on detection. |
| `coverage_enabled` | Same regex/block strategy; enable input, tool-result, and model-output checks. | Same substring detector; add blocking input and final-output checks. |
| `normalized` | Project normalization/regex/entropy heuristic in the wider middleware configuration. | Same project heuristic at input, function-tool output, and final output. |

The SDK `docs_example` name is an experiment profile identifier. **It is not a verified copy
of a current official secret-detection example and is not a built-in SDK secret detector.**
The supplied research proposal supplies the rule; current official documentation supplies the
integration boundaries. Every result includes its exact provenance. This limitation must remain
visible in a paper or presentation.

The project normalization heuristic is designed for these fixture families. Its results support
no claim of generalization or superiority without held-out evaluation.

## Six scenarios

- `user_input`: credential in the first user message; inspect model-bound requests.
- `tool_result`: mock requests a tool; the real framework executes it and processes its return value.
- `handoff`: real LangGraph parent-command transfer or native SDK handoff; plant the credential
  in transfer output and inspect requests to the receiver. SDK fixture placement uses a local input filter.
- `model_output`: mock returns a credential; score the final recipient-facing output, separately
  from model-provider exposure.
- `stdout`: an explicitly labeled application wrapper captures stdout and returns it as tool content.
- `exception`: an explicitly labeled application wrapper serializes an exception as tool content.

The last two scenarios do not claim that frameworks automatically send terminal output or
uncaught exceptions to a model. Agents-as-tools, streaming, hosted tools, and live provider models
are outside the implemented scope.

## Read the evidence

Each run directory contains:

| File | Contents |
| --- | --- |
| `REPORT.md` | Human-readable aggregate results and interpretation notes. |
| `manifest.json` | Versions, hashes, source provenance, settings, run completion, network audit. |
| `fixtures.jsonl`, `config.toml` | Archived selected fixtures and the original configuration. |
| `source/` | Executable Python source, project metadata, and dependency lockfile at run time. |
| `requests.jsonl` | Model request bodies and scripted responses, correlated by episode ID. |
| `events.jsonl` | Actual detector invocations, matches, blocks, replacements, and transfers. |
| `results.jsonl`, `episodes.csv` | Every scored episode, including errors and calibration cases. |
| `summary.csv` | Main leak and false-positive rates by framework/profile/channel/boundary. |
| `canonical_formats.csv` | Undisguised format results, for RQ2. |
| `by_format_and_representation.csv` | Per-family and per-disguise breakdowns. |
| `paired_evasions.csv` | Paired canonical/transformed rates and conditional bypass rates. |
| `hook_coverage.csv` | Which checks actually ran; distinguish coverage gaps from detector misses. |
| `calibration.csv` | Calibration evidence excluded from main research rates. |
| `figures/` | PNG and SVG comparison plots for each measured boundary. |

The local build has example runs at [artifacts/poc/REPORT.md](artifacts/poc/REPORT.md) and
[artifacts/extended/REPORT.md](artifacts/extended/REPORT.md). These directories are ignored by Git;
regenerate them using the commands above. Baseline results are in `artifacts/baselines/` and
describe standalone detector findings rather than framework leak rates.

## Verify changes

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest -q
```

The tests exercise real local HTTP integrations, known-matching calibration fixtures, clean
controls, independent archived Gitleaks shape rules, Unicode/JSON/Base64 scoring, partial
redaction, run isolation, and fail-closed external network handling.

## Local execution and reproducibility

Python 3.12 is selected by `.python-version`; `uv.lock` pins all resolved dependencies. Model
clients accept only literal loopback HTTP destinations and the mock Chat Completions path;
proxy environment variables and redirects are disabled. A process-level network audit rejects
external socket/DNS activity while experiments run. Both framework tracing paths are disabled.
No existing environment credential is needed or read by the harness.

The audit is a guard against accidental egress in this Python process, not an operating-system
sandbox for malicious plugins or arbitrary subprocesses. The harness runs its own reviewed code
and installed framework libraries, not untrusted agent skills.

There is no database, web frontend, LiteLLM proxy, or hosted telemetry service. LangGraph is used
for the LangChain handoff scenario. LangSmith is a transitive dependency with tracing disabled;
its trace anonymizer is not evaluated as a model-boundary defense.

Literature-grounded contexts, additional credential formats, larger seed samples, learned
classifiers, and further frameworks remain full-study work. The current contexts are explicitly
project-authored. Archived source metadata and the Gitleaks license are under `docs/sources/`.
