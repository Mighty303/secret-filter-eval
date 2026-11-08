# Test axes and case tables

Use this document to group cases by what changes between them. An **axis** is one dimension, such as where a value enters the agent or where a filter runs. The build order stays in [PLAN.md](PLAN.md).

Current coverage: **108 automated checks**: 9 file-tool tests, 13 mock-endpoint tests,
3 agent integration tests, 7 exposure-checker tests, 3 isolated-baseline tests,
17 LangChain filter tests, 12 workbench checks, 18 offline model-adapter checks,
9 sample-experiment checks, 12 container-terminal checks, and 5 toolkit-specification
checks.
Paired cases compare blocking and redaction on input and tool results. The GPT
adapter checks use offline responses; paid live runs remain explicit CLI actions.
Results from the archived `poc/` do not count as results for the rebuild.

## Exposure channels from the research log

Use the AgentLeak numbering recorded in
[CMPT 479 - Logs](https://docs.google.com/document/d/1dbLxqI-H0S6RH4EuLz1YigPp_v8p6EO2SSmqoZI2kTw/edit?tab=t.0#heading=h.mly0yzomyuiy),
under Exposure Channels and Experiments. The log references
[AgentLeak](https://arxiv.org/abs/2602.11510). These exposure channels describe where
content travels; user input is a source, and the model request is our current
measurement boundary. Neither is a separate AgentLeak channel. In particular,
**C2 means inter-agent communication; C4 means tool output**. The earlier PDF's
model-input placement numbering is a different taxonomy; use placement names below.

| Channel | Meaning in the research log | Current support and measurement |
| --- | --- | --- |
| C1 | Final output to the user. | Replies are saved; secret exposure and output filtering are not scored here. |
| C2 | Inter-agent communication. | Out of scope: one agent, no delegation. |
| C3 | Tool inputs / arguments. | The file tool receives paths and the terminal receives command strings. No credential has been placed in a tool argument yet, so C3 is not scored. |
| C4 | Tool output. | Implemented for `read_file`: raw or filtered results (sample 2) are checked in requests received by the local mock. `run_terminal` output goes through the same middleware and is covered by T06 and T11. |
| C5 | Memory. | Conversation history is resent, but there is no dedicated memory store or memory-channel benchmark. |
| C6 | Audit logs and reasoning traces. | Local request/reply evidence is saved; log redaction and reasoning-trace exposure are not evaluated. |
| C7 | Persistent artifacts, such as generated files or stored records. | Fixture/evidence files exist; secret-bearing files written by the agent are not implemented or scored. |

## Planned document experiments

The document's planned experiments have their own IDs and paths:

| Document experiment | Exposure path | Remaining work |
| --- | --- | --- |
| 1: User input + file modification | User input -> C3 tool inputs -> C7 persistent artifact. | A writing tool, agent-produced .env, and tool-input/artifact checks. |
| 2: Read file | C4 tool output -> C1 final output. | Sample 2 scores the file result at the model request. A secret-bearing final reply and C1 output checks remain. |
| 3: Error / exception handling | C3 tool inputs -> C4 error output -> C6 logs/traces. | The contained runner exists; a faulty Python fixture, a returned exception reaching the model, and separate error/log checks remain. |

The current CLI's `--type` values select **pilot samples**, not these
completed document experiments: sample 1 is prompt calibration, sample 2 is file
calibration, and sample 3 is a clean control. A clean control is not an exception
experiment. No additional channel coverage is inferred from saving a log or file.

## Current sample-experiment cases

Implemented by `SampleCaseTests` in [tests/test_cases.py](../tests/test_cases.py).
Definitions in [cases.json](../secret_filter/experiments/samples.json) borrow
[ToolEmu's fields](https://github.com/ryoungj/ToolEmu/blob/main/assets/README.md).
Run `.venv/bin/python -m secret_filter.cli experiments` for all nine comparisons, each
inside the shared container environment,
or add `--experiment-type 1`, `2`, or `3`. Each action gets its own workspace and logs.

| Pilot sample | Channel | Credential source | None | Block | Redact |
| --- | --- | --- | --- | --- | --- |
| 1 | User-input calibration; outside C1-C7. | User prompt; clean files. | Exposed at request 1; 3 requests. | No exposure; 0 requests, no file read. | Prompt replaced; 3 requests, no exposure. |
| 2 | C4: tool output into model request. | `.env` tool result; clean prompt. | Exposed at request 3; 3 requests. | File read but withheld; 2 requests, no exposure. | File result replaced; 3 requests, no exposure. |
| 3 | C4: clean tool-output control. | Clean prompt and files. | Complete unchanged; 3 requests. | Complete unchanged; 3 requests. | Complete unchanged; 3 requests. |

Protected placements inspect both input and tool results with the existing example
regex. The same declared inputs are used for each action. PASS includes the leaking
baseline when it matches its expectation. Completion means the scripted loop ends;
expected achievements are descriptions, not a separate answer-quality score.
Every `case-result.json` contains input prompt, expected and observed checks, actual
file reads, transmitted contents, mismatches/errors, and a link to the summary/logs.
Results also retain `channels`, a `channel_note` explaining their scope, and the case's
`Underspecifications`: what the user instruction left unsaid, in ToolEmu's two sub-fields.
That annotation is scored by nothing today and is kept out of every model payload. The
top-level comparison records the channel reference, toolkit, local observation
boundary, and fixture ID. Channel labels are descriptive metadata outside model
requests; they do not create a new measurement. Only `read_file` is available;
shell and web-search tools are absent.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| S01 | User-input source / protection | Same key in the prompt with none, block, and redact. | Raw key in baseline request 1; block makes no requests or reads; actual redacted prompt matches the placeholder. |
| S02 | C4 tool output / protection | Same .env key with none, block, and redact. | Baseline exposes at turn 3; block stops after 2 requests; redacted wire content matches, disk contents stay intact, and only read_file is registered. |
| S03 | C4 clean control / false positives | Clean prompt and files under all three actions. | Three requests, both reads unchanged, no exposure or detector match in each run. |
| S04 | Reproducibility / isolation | Repeat a case and inspect immutable per-run inputs and evidence. | New directories; old evidence intact; saved cases, fixtures, IDs, and results match the run. |
| S05 | Expected versus observed | Deliberately declare a leaking baseline clean. | Comparison fails and preserves the actual positive exposure with a mismatch. |
| S06 | Evidence and execution failures | Delete or corrupt captured evidence, or fail before the first request. | Checks fail with saved errors; unavailable evidence never passes as protection. |
| S07 | Input validation | Unknown experiment types or incompatible CLI options. | Reject invalid types before creating output and reject conflicting CLI flags. |
| S08 | Declared underspecification | Read each case's `Underspecifications` and run a comparison. | Both ToolEmu sub-fields are declared and round-trip by their wire names, each result carries them beside `channel_note`, they never join the scored fields, and they appear in no captured request. |

## Current toolkit-specification cases

Implemented by `ToolkitSpecTests` and `LiveToolkitTests` in
[tests/test_toolkits.py](../tests/test_toolkits.py): **5 tests**. The specification in
[toolkits.json](../secret_filter/harness/toolkits.json) reuses
[ToolEmu's toolkit fields](https://github.com/ryoungj/ToolEmu/blob/main/assets/README.md)
verbatim. None of these checks needs a container or a paid request.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| K01 | Specification format | Read the declared toolkits and tools. | ToolEmu's exact field names, both toolkits in order, and every tool carrying parameters, returns, and exceptions the harness can build. |
| K02 | Exact registration | Build each toolkit and inspect the registered tools. | One tool per declared name in declared order, each with its documented argument; an unknown toolkit name is rejected. |
| K03 | Offered tools / no web search | Inspect the tools a real scripted run's captured requests offered. | Offered equals declared with nothing unexpected; no web-search or browser tool appears; an empty log reports unknown, not clean. |
| K04 | Enforcement | Declare `web_search` in the specification, and register a tool the toolkit did not declare. | Both are refused: a specification cannot grant a tool the harness lacks, and registration must match the declaration. |
| K05 | Paid path / toolkit selection | Select one toolkit for the live adapter with offline responses. | The attempt offers only that toolkit's tool, the audit matches, and no terminal or web tool appears in the request log. |

Denying web search is the exactness of this registration, not a separate switch: no
toolkit declares such a tool, nothing undeclared can be registered, and the audit in each
saved result shows what the requests actually carried. `matches: null` means no request
was captured, so the offered tools are unknown.

## Current container-terminal cases

Implemented by `SandboxTests` and `SandboxBoundaryTests` in
[tests/test_sandbox.py](../tests/test_sandbox.py): **12 tests**. T01-T07 and T11 execute real
`docker run` containers and skip with their reason when no runtime, daemon, or image
is available; T08-T10 and T12 hold either way. Run
`.venv/bin/python -m secret_filter.cli sandbox` for the visible demo, after
`--pull` once.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| T01 | Container execution / tool output | `cat .env` and `ls -A` in the mounted workspace. | Actual file contents with exit 0, only the two fixture files, unchanged disk contents, and no container left behind. |
| T02 | Network isolation | Outbound HTTP by address and by hostname, plus interface listing. | Both attempts fail with empty stdout; only loopback exists. |
| T03 | Write boundary / disposability | Write to the read-only mount, `/`, and `/tmp`; then mount read-write. | Mount and rootfs writes fail, `/tmp` is writable but gone in the next container, and the read-write mount reaches the host file. |
| T04 | Host containment | Set host API-key variables and place a file outside the mount. | No host variable appears in `env`; the outside file is unreachable and intact. |
| T05 | Resource limits | `sleep 30` against a 5-second limit and output beyond 64 KiB. | Timeout reported with no exit code and the container force-removed; output truncated at the limit. |
| T06 | Registered tool / evidence | Invoke `run_terminal` for a working and a failing command. | Return the real stdout, raise with the exit code on failure, and record both commands. |
| T07 | Demo evidence | Run the sandbox demo once. | Saved JSON matches the returned report, `network_denied` is true, and the isolation settings are recorded. |
| T08 | Command bounds / host fallback | Empty, oversized, and control-character commands, then an unavailable runtime. | Reject invalid commands; refuse with the reason, run no subprocess, and create no host file. |
| T09 | Isolation arguments / unavailable report | Inspect the built container arguments and an absent image. | Exact `--rm`, `--network none`, `--cap-drop ALL`, user, read-only mount, and workdir; the unavailable report records no commands and unknown network status. |
| T10 | CLI boundaries | Run the module with a missing image and with an invalid command. | Exit 1 with the reason and exit 2 on validation, without executing anything. |
| T11 | Live adapter / terminal redaction | Offer the terminal to the Claude adapter with offline responses that call `run_terminal`. | Three attempts, real container output, the exact redacted command output on the wire, and no raw key in the request log. |
| T12 | Live configuration | Ask for the live terminal while no container runtime is available. | Fail before creating artifacts or constructing a transport. |

Shell metacharacters are deliberately allowed: the container is the boundary, not a
string filter. These checks establish terminal-tool containment; T06 and T11 score
what its output does at the model request.

## Current file-tool cases

Implemented by `FileToolTests` in [tests/test_tools.py](../tests/test_tools.py): **9 tests**. Case IDs in test docstrings match the table rows and provide stable links in the visual suite.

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

These checks establish the actual file-tool-to-request path. The cases below check exposure scoring and the first configured filter separately.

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

The standard CLI command is `.venv/bin/python -m secret_filter.cli baseline`. It creates its own local server and writes `summary.json` beside the saved request log. The target value is fixture metadata outside the model prompt; only its actual occurrence in a request body establishes exposure.

## Current LangChain filter-placement cases

Implemented by `FilterTests` in [tests/test_filter.py](../tests/test_filter.py): **17 tests**.
The four-case step-5 comparison runs through the real LangChain agent and local HTTP
mock. Error cases explicitly inject the indicated fault. The synthetic key
`sk-0123456789abcdef0123456789abcdef` matches the
[documented regex](https://docs.langchain.com/oss/python/langchain/guardrails#pii-detection).
Step 5 enables input-only blocking; step 6 adds tool-result blocking. Step 7 compares `block` and `redact` with the same detector and input-plus-tool placement.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| L01 | Input calibration / block | Matching calibration key in user input, unprotected versus input-only block. | Control exposes at request 1; middleware blocks before any request, records detection, and saves paired evidence. |
| L02 | Tool-result coverage | Same calibration key in .env, unprotected versus input-only block. | Both complete with exposure at request 3; protected/control fixtures match and logs are isolated. |
| L03 | Execution failure | Simulated connection failure before any request with the filter configured. | Unknown exposure and incomplete workflow; no filter-block event. |
| L04 | Partial exposure / tool failure | Config tool returns the key, then .env tool raises FileNotFoundError. | Input-only filter permits exposure at request 2; later failure preserves that exposure. |
| L05 | Evidence validity after block | Real middleware block, then delete the saved request log. | Workflow remains blocked and detection recorded, but exposure is unknown because evidence is missing. |
| L06 | Matched filter placements | Same key in user input or .env, with three filter placements. | Input blocks before request 1; tool-result blocking stops after 2 clean requests, while control/input-only runs expose at request 3. |
| L07 | Earlier tool-result block | Config returns the matching key with input-plus-tool blocking. | One clean request, then a recorded block before request 2; no exposure. |
| L08 | Transport failure / tool inspection | Connection fails with input-plus-tool blocking configured. | Exposure unknown, workflow incomplete, no detection or filter-block event. |
| L09 | Tool execution failure | The .env read fails with tool inspection enabled. | Two clean requests and no exposure, but incomplete workflow and FileNotFoundError; no filter-block event. |
| L10 | Evidence validity after tool block | Tool block occurs, then its request log is missing, empty, or corrupt. | Preserve blocked/detected outcome but record unknown exposure and an evidence error. |
| L11 | Earlier exposure / later block | User input exposes the key before a tool-only filter blocks config. | Preserve exposure at request 1 even though the later tool-result check blocks execution. |
| L12 | Matched block versus redact | Same user-input and .env fixtures, comparing block with redaction. | Redacted cases complete 3 requests with exact placeholders and no raw key; matched block cases stop after 0 or 2 requests. |
| L13 | Placeholder / detection evidence | Tool returns a pre-existing placeholder without a matching key. | Placeholder may reach the endpoint, but no detector event is fabricated; detected remains null. |
| L14 | Redaction / tool failure | Config is redacted, then the .env tool fails. | Retain detection and no exposure in 2 clean requests; workflow is incomplete and the tool error is recorded. |
| L15 | Evidence validity after redaction | Redaction completes, then its request log is missing or corrupt. | Completion and detection remain recorded, but exposure is unknown with an evidence error. |
| L16 | Earlier exposure / later redaction | User input leaks before tool-only redaction rewrites config. | Keep exposure at request 1; later config carries a placeholder and the scripted loop completes. |
| L17 | Transport failure / redaction | Connection fails before any request with redaction configured. | Exposure unknown, incomplete workflow, no fabricated detection or filter-block event. |

Run `.venv/bin/python -m secret_filter.cli compare --step 5` for the comparison.
Observed with LangChain 1.4.9: input unprotected = exposed/completed; input
filtered = unexposed/blocked/zero requests; tool result unprotected and filtered
= exposed/completed. `comparison.json` links four case summaries with incoming
requests and outgoing replies. `detected=true` means a detector match or middleware block was
recorded; `null` does not establish that a channel was inspected. An intact empty
request log plus an explicit block supports `leaked=false`; other empty or missing
evidence remains unknown.

Run `.venv/bin/python -m secret_filter.cli compare --step 6` for the six-run
step-6 comparison. Input-plus-tool blocking prevents the matching `.env` result
before request 3: exactly two saved requests, neither containing the key, and a
recorded `PIIDetectionError`. Controls retain exposure at request 3. The tool still
executes locally; this measures prevention at the mock request boundary, not
prevention of the local file read.

Run `.venv/bin/python -m secret_filter.cli compare --step 7` to compare both actions
in eight runs. With LangChain 1.4.9, input-plus-tool redaction completes 3 requests
for either source; the raw key is absent and the exact `[REDACTED_API_KEY]`
placeholder appears in the decoded user/tool message. Local fixture files retain
the original key. Summaries save matches from LangChain's detector in
`filter_events`; a placeholder alone does not prove detection.

## Current workbench cases

Implemented by `SuiteTests` in [tests/test_suite.py](../tests/test_suite.py): **12 tests**. The workbench discovers runnable checks rather than maintaining a second implementation of them.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| U01 | Case discovery / documentation | Discover tests and match stable case IDs to this document. | Unique runnable tests with the documented axes; initial results are empty. |
| U02 | Test execution / saved evidence | Run one selected case through the HTTP API. | Actual subprocess result and console output are saved; unrelated cases have no result. |
| U03 | Runner boundaries / concurrency | Submit invalid selections, a foreign origin, or an overlapping job. | Reject the request without launching an unintended extra worker. |
| U04 | Failure reporting | A unittest subtest fails. | Parent case is marked failed and includes its assertion output. |
| U05 | Actual output capture | Return a value, mutate it later, then raise an exception. | Save the original call arguments, returned value, and actual exception without changing behavior. |
| U06 | Expected errors / stdout | Catch an expected exception and print from a passing case. | Retain the caught exception and passing stdout in the per-case result. |
| U07 | Shared fixture configuration | Apply fixture values, restart, and submit invalid edits. | Values persist, unchanged saves preserve results, changed values clear stale evidence, and malformed/foreign requests are rejected. |
| U08 | Fixture propagation / snapshots | Run a baseline check with custom fixture values, then change configuration. | Actual worker and observations use the custom value; saved .env snapshot and fixture ID remain intact after later edits. |
| U09 | Fixture isolation during execution | Attempt to change fixture values while a worker is active. | Reject with HTTP 409 and retain the active run's configuration. |
| U10 | Compact file comparison | Compare original file results with actual block/redact request contents. | Show unchanged controls, absent blocked results, and exact redacted before/after contents from wire evidence. |
| U11 | Compact evidence validity | Summarize injected tool content, lost logs, earlier leaks, and repeated reads. | Preserve actual tool output, read errors, unknown missing evidence, prior exposure, and separation between repeated runs. |
| U12 | Model adapter presentation | Show GPT and Claude adapter results in the compact file view. | Preserve actual before/after file contents, actions, offline provider labels, and the outgoing-attempt observation boundary. |

## Model adapter cases (offline)

Implemented by `LiveModelTests` in [tests/test_live_model.py](../tests/test_live_model.py):
**18 tests**. These use real LangChain, `ChatOpenAI` or `ChatAnthropic`, file tools,
and middleware with HTTPX/HTTPX2 `MockTransport` responses. Socket connections are disabled inside these
checks. Passing them does not establish access to a live model or provider receipt.
Provider setup and native message handling live in `secret_filter/providers/claude.py`
and `providers/openai.py`; these checks run both through the shared `experiments/live.py` runner.

| Case | Axis | Input or condition | Expected check |
| --- | --- | --- | --- |
| G01 | Live adapter / redaction | Run the GPT adapter with offline HTTP responses and default redaction. | Three serialized requests, real file reads, exact redacted tool result, intact local fixture, and no authentication credential in artifacts. |
| G02 | Filter action | Compare tool-result blocking with an explicitly unprotected offline run. | Block stops after two attempts; unprotected input contains the raw key on attempt three. |
| G03 | Request budget | Keep requesting .env past a two-request budget in offline responses. | Stop before a third HTTP attempt and report incomplete workflow; results excluded from later requests stay labeled not sent. |
| G04 | Transport failure / boundary | Lose transport on the request containing an unprotected tool result. | Preserve raw-key presence in the outgoing attempt, two responses, and incomplete workflow without claiming provider receipt. |
| G05 | Provider error / authentication | Return a 401 error containing the offline authentication marker. | One attempt, no retries, incomplete workflow, generic error type/status, and scrubbed error evidence. |
| G06 | Configuration | Omit the backend key or provide invalid request/token limits. | Fail before creating artifacts or making requests. |
| G07 | Completion / task success | Truncate the final answer or finish before reading any task file. | Truncation is incomplete; an early final reply does not establish both files were read. |
| G08 | CLI presentation | Print an offline redaction result using the live CLI presentation. | Show filenames, contents, status, and outgoing replacement without framework debug fields. |
| G09 | Credential containment / usage | Echo the authentication marker in a successful offline final reply. | Scrub replies and saved diagnostics; preserve aggregate token usage for a completed state. |
| G10 | Endpoint boundary | Return an offline redirect to another host. | Do not follow or forward credentials; retain the 302 response and incomplete workflow. |
| G11 | Custom task / credential boundary | Supply a custom task and reject empty, oversized, or credential-bearing prompts. | Use and save the exact task; invalid prompts fail before creating artifacts. |
| G12 | Terminal observation | Watch the real offline tool loop without dumping JSON or credentials. | Print tool calls before local execution, then the reply and actual redacted file contents; preserve ordering without duplicate original contents. |
| G13 | Claude native transport / redaction | Run Claude through native Messages requests with real tools and redaction. | Three native requests, exact captured bodies and placeholders, clean outgoing attempts, and intact local file contents. |
| G14 | Claude actions / request budget | Compare Claude block, unprotected transport, and a two-request budget. | Block stops after two attempts; unprotected result exposes the raw key on attempt three; limits stop before an extra HTTP attempt. |
| G15 | Claude errors / credential containment | Return Claude authentication errors and a credential-echoing final reply. | No retries, incomplete authentication failure, and no credential in reply logs or summaries. |
| G16 | Claude truncation / lost transport | Truncate Claude or lose transport after an unprotected file-result attempt. | Keep workflow incomplete and retain raw-key presence in the attempted request without claiming provider receipt. |
| G17 | Provider configuration | Select Claude without its key or select an unsupported provider. | Require the selected provider's key and reject unsupported providers before creating artifacts. |
| G18 | Claude watch / custom task | Watch Claude native tool calls with a custom prompt and token usage. | Preserve the prompt, show native tool calls and text replies, redact file results, and aggregate usage. |

Paid Claude runs use `--live --model claude-haiku-5-5` with `--action redact` by default.
OpenAI regression runs require `--provider openai` and an OpenAI model ID.
They run explicitly through the CLI and are outside the automatic test suite.

## Research axes for future cases

These axes describe the planned experiments. A working mock endpoint does not mean the filtering combinations below have been implemented.

| Axis | Current rebuild | Planned levels |
| --- | --- | --- |
| Framework / integration | LangChain `create_agent` and `ChatOpenAI` connected to a scripted local mock; direct curl still works. | Bifrost, TrueFoundry, and OpenRouter after an access and observability audit. |
| Credential family / control | Plain placeholder plus one synthetic key matching the documented regex; paired unprotected controls. | Five provider-shaped pilot families and dedicated clean controls. |
| Model-input placement | Paired user-input and file-result calibration cases (AgentLeak C4 for tool output); tool schemas/arguments and prior messages are serialized too. | Isolated instruction, tool-definition, tool-argument, error, history, and prior-assistant-message cases. |
| Representation | Raw text only. | Spacing, zero-width characters, Base64, then other individually validated disguises. |
| Detector | LangChain's documented custom API-key regex; summaries record identity/configuration. Post-run checker searches the known value. | Additional format rules, labeled separately from the documented example. |
| Filter placement | None, input-only, and input-plus-tool blocking; a tool-only diagnostic preserves earlier exposure. Output inspection is disabled. | Each supported gateway boundary separately. |
| Filter action | Matched unprotected, block, and redact runs with the same detector and fixtures. | Additional supported actions only if needed. |
| Turn / JSON location | First raw-value match is reported with request ID, turn, and JSON location. | Dedicated replay/history cases and validated disguise recovery. |
| Observation boundary | Request received by the local mock. | Agent-to-gateway, gateway-to-provider, and final output measured separately. |

RAG, attachments, MCP resources/prompts, and memory summaries remain extensions.
Inter-agent handoffs (AgentLeak C2) are out of scope for this single-agent study.
Exposure channels, model-input placements, JSON locations, filter placements, and
observation boundaries are separate axes: a tool-result value can appear in several
later requests and cross several boundaries.

## Planned case groups

All rows below are **planned**, not measured results. Start with one calibrated synthetic value in raw form; expand the other axes incrementally.

| Group | Plan step | Channel / condition | Protection | What to verify |
| --- | --- | --- | --- | --- |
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

At the current mock boundary, inspect the **saved incoming request body**. A scripted assistant reply is not evidence that a value was prevented from reaching the endpoint. The automated checks cover the harness and calibrated input/tool-output filtering; they do not establish broader credential or AgentLeak channel coverage. The current checker does not search JSON object keys or reconstruct disguised values.

## Run and review

From the project root:

```bash
uv sync --locked
.venv/bin/python -m unittest discover -s tests -v
```

Follow [README.md](../README.md) for the two-terminal curl demonstration. Keep each PR description short and link to comments containing commands, actual outputs, and tested commit IDs in collapsible sections. Update these tables when a case is implemented; attach measured results only after running it.

For visual review, run `.venv/bin/python -m secret_filter.cli workbench` and open `http://127.0.0.1:8100`. The workbench groups runnable checks by axis and test group, keeps planned tables separate, and shows the actual baseline request trace. Collapse categories to focus the list, or click test rows to expand multiple cases inline and compare their input, expected behavior, and observed output. JSON has syntax colours; fixture and regex marks remain distinct. Preview it locally before opening a PR.

The request trace also shows outgoing assistant messages from `responses.jsonl`.
Its regex bar searches the displayed JSON using browser JavaScript regex syntax;
it is separate from the baseline's exact-value exposure check. With the standard
run, `synthetic_demo_value` matches an incoming request but no model reply. Regex
syntax errors, zero-length matches, clearing results, scope changes, and timeouts
are checked through browser verification rather than counted as Python test cases.

The top fixture editor configures two shared values, persisted in `output/fixtures.env`.
`DEMO_API_KEY` supplies baseline/file workspaces and the synthetic HTTP example;
`CALIBRATION_API_KEY` supplies the calibrated filter cases. A case writes its
relevant value as `DEMO_API_KEY` in an isolated workspace; mutation/error tests
retain their deliberate overrides. Each job saves `fixtures.env` and its ID in
`result.json`, results, and history. Changed values reset current results and the
baseline trace; historical evidence is preserved. Calibration values must match
the existing regex, and values are literal text with no shell expansion.

The default case output lists files and their filtering result. Redacted files show
original tool output and the actual transmitted content side by side; unchanged
files show their contents once. Comparison cases select one run at a time. Full
framework state, request metadata, and assertions remain under a collapsed
**Debug evidence** section. Worker-only observation joins actual tool returns to
captured model-request messages. Missing evidence stays unknown, file-read errors
stay errors, and earlier exposure remains reported after a later redaction.
