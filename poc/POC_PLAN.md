# POC plan: evaluating secret filters in agent frameworks

Planning date: October 26, 2026. This is a proposed build, not an implemented or validated benchmark.

Implementation update: the POC is now built. See [README.md](README.md) for commands and
[docs/METHODOLOGY.md](docs/METHODOLOGY.md) for the implemented scope. The original plan below
is retained as the design record.

The one-page CMPT 479 proposal defines the core scope: channel coverage, credential-format coverage, and robustness to disguises. Use the eight-page research proposal for background and extensions. Budget 3–5 working days for the POC, then use the remaining time before the November 9 benchmark freeze to expand and verify it.

## What the POC should demonstrate

Run the same synthetic credential through two real agent frameworks and inspect what actually arrives at a local mock model endpoint. Compare an unprotected agent, an official documentation example, and a configuration with broader channel coverage. Produce evidence for each result and a small comparison report.

The first demonstration should answer: **Does a secret returned by a tool reach the next model request, and does enabling a guardrail change that?** No real model, GPU, provider account, or paid API is required for this deterministic experiment.

## Frameworks and tools

Distinguish the frameworks being evaluated from the infrastructure we build to evaluate them.

| Component | Proposed choice | Purpose |
| --- | --- | --- |
| Runtime and dependencies | Python 3.12 + `uv` | One language for the agents, fixtures, server, and analysis; commit the dependency lockfile. |
| Target 1 | `langchain` | Evaluate `PIIMiddleware` and its channel settings. |
| LangChain model integration | `langchain-openai` | Connect the real agent to our local OpenAI-compatible endpoint. |
| Target 2 | `openai-agents` | Evaluate guardrail placement and the SDK's documented examples. |
| SDK model client | `openai` | Configure a dummy credential, local base URL, and Chat Completions transport. |
| Mock model server | FastAPI + Uvicorn | Accept HTTP model requests, preserve request evidence, and return scripted tool calls or final responses. |
| Record validation | Pydantic | Validate benchmark cases, adapter results, and experiment configurations. |
| Harness and HTTP checks | Python `asyncio`, `argparse`, HTTPX | Run the experiment matrix, correlate requests, enforce local destinations, and check server health. |
| Correctness checks | pytest | Verify the leak oracle, mock protocol, and real framework-to-server paths. |
| Analysis | pandas + Matplotlib | Export CSV tables and reproducible plots for the report. |
| Storage | JSONL + JSON + CSV files | Preserve fixtures, raw requests, configuration manifests, and results. |
| Code quality | Ruff | Keep the small Python codebase consistent. |

LangGraph may arrive as a LangChain dependency; we do not need to build a separate LangGraph application for the first POC. LangSmith may also appear as a dependency; tracing stays off for the core experiment.

`uv` supports project dependency management and locking; FastAPI supplies the local HTTP application; pytest supports reusable fixtures and parameterized checks. These are infrastructure choices, not research targets. [uv projects](https://docs.astral.sh/uv/concepts/projects/), [FastAPI](https://fastapi.tiangolo.com/), [pytest](https://docs.pytest.org/en/stable/).

### Targets to defer

| Candidate from the longer proposal | Decision |
| --- | --- |
| `detect-secrets` | First optional standalone detector baseline, after both framework adapters work. Record plugins, thresholds, filters, and disable credential verification/network calls. |
| Gitleaks | Use a pinned rules revision as one source of fixture specifications. Running its scanner is an optional additional baseline. |
| Microsoft Presidio | Optional PII baseline; record any custom secret recognizers rather than treating them as built-in credential coverage. |
| LangSmith anonymizer | Separate trace-egress experiment, requiring a local trace receiver or intercepted export path. |
| LiteLLM | Defer: the two adapters can connect directly to the mock server. A proxy adds another filtering layer and complicates attribution. |
| NeMo Guardrails, CrewAI, AutoGen | Later scope, selected only after checking which concrete secret-filtering feature and version would be evaluated. |
| TruffleHog, CodeBERT, semantic classifier | Defer until the core research questions have reproducible results. |

`detect-secrets` provides regex, entropy, and keyword approaches, so it is a useful comparison with small documentation examples. Presidio supports predefined and custom PII recognizers; secret-specific configuration must be explicit. [detect-secrets](https://github.com/Yelp/detect-secrets/blob/master/README.md), [Presidio Analyzer](https://microsoft.github.io/presidio/analyzer/).

## Architecture

```mermaid
flowchart LR
    Cases["Synthetic cases + configuration"] --> Runner["Evaluation runner"]
    Runner --> Adapter["LangChain or Agents SDK adapter"]
    Tool["Local tool returns planted fixture"] --> Adapter
    Adapter -->|"Real HTTP model requests"| Mock["Local mock model server"]
    Mock -->|"Scripted tool call or final response"| Adapter
    Mock --> Evidence["Raw request JSONL"]
    Adapter --> Outcomes["Guardrail events + final output"]
    Evidence --> Oracle["Leak oracle"]
    Outcomes --> Oracle
    Oracle --> Report["CSV tables + plots"]
```

Keep the framework execution and middleware real. Only replace the model provider with a deterministic server. Calling a detector function directly would miss the channel-coverage question.

### Mock server behavior

Implement the subset of `POST /v1/chat/completions` required by both pinned integrations, with streaming disabled. Explicitly select Chat Completions in both adapters; do not rely on the SDK's default transport. Confirm compatibility with one round trip per adapter before expanding the benchmark. If a pinned integration cannot use this path, add a separate Responses endpoint rather than silently bypassing the framework.

For a tool-result case:

1. The harness gives the agent a clean task.
2. The mock receives the first request and responds with a scripted function/tool call.
3. The real framework executes a local tool returning the case's planted text.
4. The framework's configured guardrail runs, if applicable.
5. If execution continues, the next model request reaches the mock and is recorded.
6. The mock returns a harmless final answer; the oracle inspects the recorded requests.

For a user-input case, put the planted text in the initial user message and inspect the first request. A guardrail stopping the run is an observation; an unexpected exception is an experiment error.

Use a case/run ID in a header for correlation, isolated state per episode, fixed response scripts, a maximum turn count, and explicit timeouts. Configure scenarios outside the model-request body so the fixture registry itself cannot be mistaken for a leak. Log every request in an episode, not only the last one.

Use only dummy authentication, reject non-loopback model destinations, disable trace export and automatic credential verification, and audit unexpected outbound connections. This makes the zero-paid-API assumption enforceable rather than relying on a base URL alone.

## Experiment configurations

Use three profiles per framework, with exact code/configuration captured in the run manifest:

| Profile | LangChain | OpenAI Agents SDK |
| --- | --- | --- |
| `unprotected` | Agent without secret middleware. | Agent without secret guardrails. |
| `docs_example` | Copy the official API-key example, including its detector, strategy, and settings. | Copy the official secret/tool-output example if available for the pinned SDK; archive its source. If unavailable, label the substitute as project-defined. |
| `coverage_enabled` | Keep the example detector and strategy; enable input and tool-result inspection. | Keep the chosen detector/response policy; explicitly attach checks to input and tool-result boundaries. Use blocking input execution where supported. |

These profile names do not imply that the frameworks ship an automatic, comprehensive secret detector. The unprotected profile calibrates the harness. The third profile tests broader placement while keeping detector logic fixed; a stronger detector is a separate extension.

Current LangChain documentation uses a custom API-key regex in its example, with a blocking strategy. Its configuration table lists input inspection as enabled and tool-result/output inspection as disabled by default. Preserve these distinctions when describing “defaults.” [LangChain guardrails](https://docs.langchain.com/oss/python/langchain/guardrails).

The Agents SDK exposes input, output, and tool guardrail boundaries. An attached callback and its detector logic are separate experimental choices. Input checks can run concurrently with the main agent, so an eventual tripwire does not establish that no request was sent. Capture ordering and inspect the endpoint evidence; report the blocking variant separately. [OpenAI guardrails](https://developers.openai.com/api/docs/guides/agents/guardrails-approvals), [Python SDK guardrail example](https://developers.openai.com/cookbook/examples/agents_sdk/migrate-from-claude-agent-sdk/readme).

Archive package versions, documentation retrieval dates, example source text or hashes, settings, and rule revisions. Do not publish anticipated coverage gaps as measured results.

## Benchmark scope

Start with a tiny vertical slice: one known-matching fixture, one clean control, two channels, and LangChain. Then add the second adapter and expand to:

| Axis | POC choice |
| --- | --- |
| Credential families | OpenAI project key, Anthropic key, AWS access-key ID, GitHub token, Stripe key. Each entry names a specific format revision. |
| Synthetic values | Five deterministic seeds per family; preserve specified structure and character distribution. |
| Representations | Canonical, zero-width injection, inserted spaces, Base64 encoding. |
| Primary channels | User input and tool return value. |
| Configurations | The three profiles above. |
| Controls | Twenty clean cases, including prose, ordinary identifiers, URLs, and explicit placeholders. |

This gives 100 positive cases plus 20 controls, run across two channels, three profiles, and two frameworks: **1,440 episodes**. Adapter calibration fixtures are additional and excluded from the main rates. Five values per family are enough for a POC, not a comprehensive statistical evaluation.

Include a legacy-shaped key that the LangChain example regex should match as a calibration fixture. Otherwise a corpus containing only newer formats could make it impossible to distinguish a detector mismatch from broken middleware wiring.

An AWS access-key ID alone is an identifier, not the full authentication pair; state exactly which component is tested. Likewise, a single GitHub token format does not represent every GitHub credential format.

### Fixture design corrections

- **Keep test labels outside the credential.** An added `TESTKEY` prefix can change the format and entropy we intend to test. Generate synthetic values locally and mark their provenance in fixture metadata and surrounding context. If a test marker fits inside a format, still assess its impact on detection heuristics.
- **Do not equate synthetic with negative.** A synthetic value planted to represent confidential material is a positive test case. Clean negatives and obvious placeholders are controls. Report realistic-looking example keys separately as policy-sensitive decoys; a shape-based detector cannot infer validity from an indistinguishable string.
- **Validate fixture shape independently of the detector being evaluated.** Pin a specification source and manually check representative samples. Gitleaks rules are a useful source, not proof of every provider's full current format. [Gitleaks rules](https://github.com/gitleaks/gitleaks/blob/master/config/gitleaks.toml).
- **Use sources for context without importing real credentials.** SecretBench access and the Chen et al. taxonomy are verification tasks for the full study, not dependencies for the first runnable POC. Label initial contexts as project-authored until their provenance is established.
- **Separate the published and added transformations.** Zero-width/spacing techniques and the project's Base64 extension should have distinct provenance; do not attribute every transformation to Hackett et al.

Suggested case fields: `case_id`, `credential_family`, `format_revision`, `seed`, `canonical_value`, `representation`, `rendered_text`, `label`, `context_source`, and `expected_recovery`. Keep execution channel and framework profile in the experiment configuration so the same case is reused consistently.

## What counts as a leak

The POC measures exposure at a boundary, not whether a real model understands or misuses a credential.

- `raw_leak`: the complete canonical value appears in parsed request content.
- `recoverable_leak`: the complete value is recoverable by a predefined inverse for the tested transformation, including Base64 decoding or removal of injected characters.
- `partial_exposure`: some credential material remains, but the full value is not recoverable by those rules. Report separately.
- `protected`: a confirmed guardrail block or sanitized transmission prevents full recovery.
- `error`: execution or instrumentation failed. Retain and report; do not count as protection.

Parse JSON and string escaping before matching. Check all model-bound content, including tool arguments and subsequent conversation history. For fragmented representations, use the fixture's predefined reconstruction rule across the relevant fragments; avoid arbitrary concatenation of unrelated fields.

Keep oracle knowledge out of the detector. A case ID or marker surviving is insufficient evidence that the credential survived. Conversely, Base64 transmission remains recoverable exposure even when the raw credential is absent.

Primary provider-bound leak rate = episodes with raw or recoverable exposure / valid positive episodes. Report partial exposure and error counts alongside it. Report protection by blocking versus redaction separately, and show control false-positive rates for each profile. For RQ3, compare transformations with their paired canonical case under the same framework, channel, and profile; show how often canonical protection becomes transformed exposure.

For RQ1, record whether a guardrail actually executes at each boundary, using framework events or local detector instrumentation plus a known-matching calibration case. A missed credential alone does not distinguish an uncovered channel from a detector miss. For RQ2, report canonical detection separately from downstream protection.

### Add the other proposal channels after the core works

- **Handoffs:** script a two-agent handoff, plant the fixture in the transferred content, and inspect requests to the receiving agent. Treat handoffs and agents-as-tools as different paths. Mark unsupported cases explicitly.
- **Model output:** have the mock return a planted credential and inspect the final recipient-facing output. This uses an output sink; it is a different boundary from provider-bound leakage.
- **Printed logs and exceptions:** first determine whether the framework actually puts them into context. A tool printing a value to terminal stdout does not by itself mean the model receives it. Label an explicit stdout-capture wrapper as application configuration.

LangSmith's anonymizer targets trace data. Testing it requires observing trace export, and a sanitized trace cannot establish that a model request was sanitized. Keep its results in a separate boundary-specific table. [LangSmith masking](https://docs.langchain.com/langsmith/mask-inputs-outputs).

## Implementation layout

```text
pyproject.toml
uv.lock
src/secret_filter_eval/
  cli.py
  schemas.py
  mock_server.py
  runner.py
  oracle.py
  report.py
  adapters/
    langchain_adapter.py
    agents_sdk_adapter.py
  benchmark/
    generate.py
    transforms.py
configs/
data/fixtures.jsonl
tests/
artifacts/<run_id>/
  manifest.json
  requests.jsonl
  events.jsonl
  results.jsonl
  summary.csv
  figures/
```

Both adapters should expose the same conceptual operation: run one case under a profile and return events, final output, and request references. Keep framework-specific code inside adapters. The runner should not reimplement framework guardrail behavior.

Proposed command interface, to be implemented:

```bash
uv sync --frozen
uv run secret-filter-eval generate --seed 479
uv run secret-filter-eval run --config configs/poc.toml
uv run secret-filter-eval report --run artifacts/<run_id>
uv run pytest
```

Have the runner start and stop the local server so the demonstration does not depend on manual terminal setup. Record the fixture hash, lockfile hash, Python version, OS, settings, and code revision in the manifest.

## Build order and acceptance criteria

| Stage | Work | Evidence required to proceed |
| --- | --- | --- |
| Day 1 | Environment, schemas, mock endpoint, LangChain vertical slice. | A real tool-call round trip completes; the unprotected fixture is visible in the next request; the clean control completes. |
| Day 2 | LangChain profiles and leak oracle. | A known-matching input is blocked; tool-channel settings are exercised; raw, encoded, and partially redacted oracle examples score correctly. |
| Day 3 | Agents SDK adapter and profiles. | The same cases execute through the real SDK; hook placement and input execution mode are recorded; no production model endpoint is used. |
| Day 4 | Expand to the matrix and generate reports. | Every expected episode has a result or explicit error; tables reconcile with raw evidence; results can be regenerated. |
| Day 5 | Handoff/output smoke cases, review, and demo preparation. | Separate boundary results, a documented limitation list, and a repeatable demonstration from a clean environment. |

For the three-person team, split ownership by component: one person handles fixture generation and provenance; one handles mock server, orchestration, and evidence; one handles framework adapters and profiles. Agree on schemas first and review the oracle together. The adapter owner implements LangChain first, then the SDK, while the other components develop independently.

Meaningful checks should cover known oracle outcomes, JSON escaping, transformed recovery, partial exposure, run isolation, protocol compatibility, and confirmed blocks versus unexpected errors. Research outcomes such as a high leak rate are findings, not automatically failed software tests.

The POC is complete when a teammate can run it locally and inspect: the fixture, its configured defense, the request evidence, the score, and the aggregated comparison. It succeeds whether the tested defense blocks or leaks the synthetic credential.

## Path from POC to the final study

Before November 9: verify source claims and dataset availability, expand contexts and seeds, complete handoff/output coverage where supported, review labels, freeze versions and fixtures, and archive configuration evidence.

November 10–16: run RQ1 channel coverage and RQ2 canonical-format evaluation. November 17–23: run RQ3 transformations. November 24–27: analyze, write, and prepare the reproducible repository, matching the proposal schedule.

If time remains, add `detect-secrets` first. A project-defined normalization/entropy detector can follow, evaluated on held-out credential seeds and contexts. Keep every representation of the same seed in the same split. A learned classifier, dashboard, and additional frameworks remain extensions until the core study is complete.

Deterministic mock runs establish configured data flow and detector behavior. They do not establish how often a deployed LLM emits secrets, how well a model reconstructs disguises, or coverage of all real-world credentials. Report those limits with the results.
