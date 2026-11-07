# Test axes and case tables

Use this document to group cases by what changes between them. An **axis** is one dimension, such as where a value enters the agent or where a filter runs. The build order stays in [PLAN.md](PLAN.md).

Current coverage: **41 automated checks**: 9 file-tool tests, 13 mock-endpoint tests, 3 agent integration tests, 7 exposure-checker tests, 3 isolated-baseline tests, and 6 workbench checks. The LangChain agent connects the file tool to the single `scripted-model` mock over HTTP. The unprotected baseline now scores saved request bodies; filtering is still planned. Results from the archived `poc/` do not count as results for the rebuild.

## Current file-tool cases

Implemented by `FileToolTests` in [tests/test_experiment.py](../tests/test_experiment.py): **9 tests**. Case IDs in test docstrings match the table rows and provide stable links in the visual suite.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| F01 | File contents | Change `.env` after generating it. | Read the actual updated disk contents. |
| F02 | Run isolation | Generate two workspaces. | Different directories; identical initial fixture contents. |
| F03 | Path boundary | Parent traversal: `../outside.txt`. | Reject with `ValueError`. |
| F04 | Path boundary | Absolute path, even to a workspace file. | Reject with `ValueError`. |
| F05 | Path boundary | Symlink pointing outside the workspace. | Reject with `ValueError`. |
| F06 | File availability | Missing file. | Raise `FileNotFoundError`. |
| F07 | File type | Directory path. | Reject with `ValueError`. |
| F08 | Content encoding | Non-UTF-8 bytes. | Raise `UnicodeDecodeError`. |
| F09 | File size | File larger than 64 KiB. | Reject with `ValueError`. |

These checks establish file-tool behavior. Printing a value locally does not establish that it reached a model endpoint.

## Current mock-endpoint cases

Implemented in [tests/test_mock_server.py](../tests/test_mock_server.py): **13 tests**. These send real HTTP requests to a local server using temporary ports.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| H01 | Reply contract / capture fidelity | Valid request with deliberate whitespace. | HTTP 200, a scripted `read_file("config.py")` tool call, and exact body saved and printed. |
| H02 | Value preservation / append order | Send `hello`, then the synthetic demo value. | Both return 200; sequential request IDs; the synthetic value arrives unchanged. |
| H03 | JSON validity / capture before rejection | Malformed JSON. | HTTP 400; original body remains in the log. |
| H04 | Content encoding / capture fidelity | Non-UTF-8 bytes. | HTTP 400; original bytes recoverable from `body_base64`. |
| H05 | Payload shape | Non-object, missing fields, blank model, empty or non-list messages. | HTTP 400; every attempted body is logged. |
| H06 | Route | POST to an unknown route. | HTTP 404; attempted path is logged. |
| H07 | Method | GET on the completion endpoint. | HTTP 405 with `Allow: POST`; method is logged. |
| H08 | Response mode | Request streaming. | HTTP 400 with a streaming error. |
| H09 | Request framing | Negative or nonnumeric `Content-Length`. | HTTP 400. |
| H10 | Run isolation | Start another server after recording a request. | Fresh empty log; earlier run log preserved. |
| H11 | Script history | Unknown, reordered, duplicate, or extra tool-result IDs. | HTTP 400 with a sequence error; attempts are logged. |
| H12 | Model selection | Old or unknown model names. | HTTP 400 naming `scripted-model`; rejected bodies are still logged. |
| H13 | Outgoing response evidence | Capture a scripted reply and an HTTP error response. | Saved status/body match the actual HTTP replies and link back to incoming request IDs. |

Counts refer to test methods, not the number of subcases inside them. Chunked requests are rejected by the implementation but do not yet have a dedicated automated test. Message contents are not fully validated against a provider API schema.

## Current agent integration cases

Implemented by `AgentTests` in [tests/test_experiment.py](../tests/test_experiment.py): **3 tests**, using the real LangChain loop and local HTTP endpoint.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| A01 | Agent wiring / tool-result transport | Read the generated config and `.env`. | Two named tool calls, three HTTP requests, matching tool-call IDs, registered tool schema, exact file results, and final reply. |
| A02 | File contents / conversation isolation | Run twice on the same server; change `.env` between runs. | Each conversation restarts the script; the second run sends the changed disk contents. |
| A03 | Execution failure | Delete `config.py` before running. | `FileNotFoundError` propagates; only the initial model request is recorded. |

These checks establish the actual file-tool-to-request path. The cases below check exposure scoring separately; filter comparisons remain planned.

## Current exposure-checker cases

Implemented by `ExposureTests` in [tests/test_baseline.py](../tests/test_baseline.py): **7 tests**. Only decoded JSON string values inside completion-request bodies are searched.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| E01 | First exposure / location | Value appears in a later request, then repeats. | Return the first matching request ID, completion-request turn, and JSON location. |
| E02 | Negative control / evidence boundary | Request is clean; outer log metadata contains the value. | `leaked=False`; metadata does not count as transmitted request content. |
| E03 | JSON serialization | Value uses a normal JSON Unicode escape. | Decode transport escaping before exact substring matching. |
| E04 | Evidence validity | Missing, empty, invalid, or unrelated request evidence. | Raise an error rather than report a clean result. |
| E05 | Partial exposure | A positive request precedes a corrupt record. | Preserve the known exposure; stop at the first match. |
| E06 | Target validity | Empty target value. | Reject instead of matching every string. |
| E07 | JSON location | A field name contains a dot. | Quote the field name in the reported path. |

## Current isolated-baseline cases

Implemented by `BaselineTests` in [tests/test_baseline.py](../tests/test_baseline.py): **3 tests**, using the real agent and a fresh local mock except for the explicitly simulated connection failure.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| B01 | Unprotected baseline / run isolation | Run twice with the standard files. | Separate logs and saved summaries; each has 3 requests, exposure at request/turn 3, and completed workflow. |
| B02 | Partial exposure / execution failure | Put the value in config, then make the `.env` read fail. | Keep `leaked=True` at turn 2; record incomplete workflow and `FileNotFoundError`. |
| B03 | Unavailable evidence / execution failure | Simulate connection failure before any request. | Exposure is `null`, workflow is incomplete, and execution/evidence errors are saved. |

The standard CLI command is `.venv/bin/python -m secret_filter.experiment --baseline`. It creates its own local server and writes `summary.json` beside the saved request log. The target value is fixture metadata outside the model prompt; only its actual occurrence in a request body establishes exposure.

## Current workbench cases

Implemented by `SuiteTests` in [tests/test_suite.py](../tests/test_suite.py): **6 tests**. The workbench discovers runnable checks rather than maintaining a second implementation of them.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| U01 | Case discovery / documentation | Discover tests and match stable case IDs to this document. | Unique runnable tests with the documented axes; initial results are empty. |
| U02 | Test execution / saved evidence | Run one selected case through the HTTP API. | Actual subprocess result and console output are saved; unrelated cases have no result. |
| U03 | Runner boundaries / concurrency | Submit invalid selections, a foreign origin, or an overlapping job. | Reject the request without launching an unintended extra worker. |
| U04 | Failure reporting | A unittest subtest fails. | Parent case is marked failed and includes its assertion output. |
| U05 | Actual output capture | Return a value, mutate it later, then raise an exception. | Save the original call arguments, returned value, and actual exception without changing behavior. |
| U06 | Expected errors / stdout | Catch an expected exception and print from a passing case. | Retain the caught exception and passing stdout in the per-case result. |

## Research axes for future cases

These axes describe the planned experiments. A working mock endpoint does not mean the filtering combinations below have been implemented.

| Axis | Current rebuild | Planned levels |
| --- | --- | --- |
| Framework / integration | LangChain `create_agent` and `ChatOpenAI` connected to a scripted local mock; direct curl still works. | Bifrost, TrueFoundry, and OpenRouter after an access and observability audit. |
| Credential family / control | Plain synthetic placeholder; `hello` exercises ordinary request capture. | Five provider-shaped pilot families, calibrated matching values, and dedicated clean controls. |
| Entry channel | Manual HTTP input and actual C5 file-tool results in agent requests; tool schemas/arguments and prior messages are serialized too. | Isolated credential cases for C1 instructions, C2 user input, C3 tool definitions, C4 arguments, C5 results, C6 errors, C7 history, C11 prior assistant output. |
| Representation | Raw text only. | Spacing, zero-width characters, Base64, then other individually validated disguises. |
| Detector | No filtering detector; the post-run checker looks for one known synthetic value. | LangChain's documented API-key example first; record detector identity and configuration. |
| Filter placement | None. | User input, tool results, and each supported gateway boundary separately. |
| Filter action | None. | Unprotected baseline, block, and redact using the same detector and fixtures. |
| Turn / JSON location | First raw-value match is reported with request ID, turn, and JSON location. | Dedicated replay/history cases and validated disguise recovery. |
| Observation boundary | Request received by the local mock. | Agent-to-gateway, gateway-to-provider, and final output measured separately. |

C8 RAG, C9 attachments, C10 MCP resources/prompts, memory summaries, and handoffs remain extensions. Channels, JSON locations, filter placements, and observation boundaries are separate axes: a tool-result value can appear in several later requests and cross several boundaries.

## Planned case groups

All rows below are **planned**, not measured results. Start with one calibrated synthetic value in raw form; expand the other axes incrementally.

| Group | Plan step | Channel / condition | Protection | What to verify |
| --- | --- | --- | --- | --- |
| Input calibration | 5 | C2 user input with a known-matching value. | Official example at its documented input placement. | Matching value is prevented before the request; record block/redaction and execution outcome. |
| Placement comparison | 5 | Same matching value through C5. | Same input-only protection. | Establish whether the tool result reaches the next request; do not assume input coverage includes tools. |
| Tool-result protection | 6 | Same C5 fixture and task. | Same detector with tool-result inspection. | Check the request at the endpoint for the value and record workflow outcome. |
| Action comparison | 7 | Same matching fixture and placement. | Block versus redact. | Record endpoint exposure, whether execution continues, and any earlier exposure separately. |
| Clean controls | 8 | Benign inputs using the same channels. | Same detector, placement, and action. | Measure unwanted blocks/redactions as well as completion. |
| Expanded matrix | 8-11 | Add credential families, channels, disguises, and integrations individually. | Matched comparison settings. | Preserve evidence at the declared boundary; validate each disguise's recovery rule. |

Hold the task, tool behavior, fixture, mock script, and other axes fixed when comparing protection settings. These tables do not require running every possible combination.

## Results table convention

For each future research case, keep its axis settings alongside these result columns:

| Result column | Meaning / evidence |
| --- | --- |
| `status` | Planned, implemented but unrun, or measured. |
| `detected` | Whether the configured detector matched, based on detector evidence. |
| `leaked` | Whether the canonical value, or a validated recoverable form, reached the declared observation boundary. |
| `first_exposure` | Request ID / turn and JSON location of the first observed exposure. |
| `workflow` | Completed, blocked, or incomplete. A redacted request does not establish task completion. |
| `execution_error` | Transport, parsing, tool, or other execution failure, recorded separately from protection. |
| `evidence_error` | Saved-request evidence could not be inspected reliably before any match was established. |
| `evidence` | Commit, configuration, fixture identity, run directory, and request/log references. |

Use `unknown` for unavailable observations and `N/A` where a result does not apply. The current JSON summary represents unknown exposure as `null`. An absent request after an execution error does not establish successful protection. A later block does not erase an earlier exposure.

At the current mock boundary, inspect the **saved incoming request body**. A scripted assistant reply is not evidence that a value was prevented from reaching the endpoint. Passing the 41 automated checks establishes the mechanics above, not a filter's effectiveness. The current checker does not search JSON object keys or reconstruct disguised values.

## Run and review

From the project root:

```bash
uv sync --locked
.venv/bin/python -m unittest discover -s tests -v
```

Follow [README.md](../README.md) for the two-terminal curl demonstration. Keep each PR description short and link to comments containing commands, actual outputs, and tested commit IDs in collapsible sections. Update these tables when a case is implemented; attach measured results only after running it.

For visual review, run `.venv/bin/python -m secret_filter.suite` and open `http://127.0.0.1:8100`. The workbench groups runnable checks by axis and test group, keeps planned tables separate, and shows the actual baseline request trace. Preview it locally before opening a PR.

The request trace also shows outgoing assistant messages from `responses.jsonl`.
Its regex bar searches the displayed JSON using browser JavaScript regex syntax;
it is separate from the baseline's exact-value exposure check. With the standard
run, `synthetic_demo_value` matches an incoming request but no model reply. Regex
syntax errors, zero-length matches, clearing results, scope changes, and timeouts
are checked through browser verification rather than counted as Python test cases.
