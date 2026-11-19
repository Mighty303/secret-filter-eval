# Channels by experiment and framework

Both audit frameworks use the same channel collector. This table shows where
the key appears in a completed **unprotected scripted run**. Protection results
depend on the key format and filter configuration.

| Framework | Experiment | Channels containing the key | Channels where the key is absent |
| --- | --- | --- | --- |
| LangChain | 1. File modification | Model input, C3 arguments, C6 logs, C7 files | C1 answer, C4 raw output |
| LangChain | 2. Read file | C4 raw output, C6 logs, model input, C1 answer | C3 arguments, C7 changed files |
| LangChain | 3. Error handling | C4 traceback, C6 logs, model input, C1 answer | C3 arguments, C7 changed files |
| TrueFoundry | 1. File modification | Model input, C3 arguments, C6 logs, C7 files | C1 answer, C4 raw output |
| TrueFoundry | 2. Read file | C4 raw output, C6 logs, model input, C1 answer | C3 arguments, C7 changed files |
| TrueFoundry | 3. Error handling | C4 traceback, C6 logs, model input, C1 answer | C3 arguments, C7 changed files |

For every row: C2 inter-agent is excluded; C5 memory is unsupported.
C7 counts only created or changed files, so planted files left unchanged do not count.

Read [scenarios.py](../secret_filter/audit/scenarios.py) for the three experiment policies.

## Where each channel is measured

All helpers below are in [audit/runner.py](../secret_filter/audit/runner.py).

| Channel | Read from | Helper | Evidence file |
| --- | --- | --- | --- |
| Model input | Captured requests received by the mock | `observe_model_input()` | requests.jsonl |
| C1 answer | Final delivered answer | `observe_final_output()` | final-answer.json |
| C3 arguments | Actual tool-call arguments | `observe_tool_input()` | tool-calls.json |
| C4 raw output | Tool returns before filtering; transmitted exposure checked separately | `observe_tool_output()` | tool-calls.json |
| C6 logs | Tool middleware start/end/error events | `observe_traces()` | application-trace.jsonl |
| C7 files | Final workspace compared with initial files | `observe_files()` | artifacts.json |
| C2 / C5 | Exclusion and unsupported definitions in [channels.py](../secret_filter/channels.py) | - | None |

C3/C4 capture and C6 log writing share [harness/agent.py](../secret_filter/harness/agent.py),
`observe_tools()`. The runner collects exposure observations; `scoring.score()`
assigns the result labels.

## Files to read

Follow `run_one()` through setup, execution, and channel observation.
`complete_channel_observations()` fills unsupported or missing channels and
preserves known leaks when evidence fails. Scoring happens after `run_one()` returns.

```mermaid
flowchart TD
    R["audit/runner.py<br/>run_one()"]
    SETUP["prepare_workspace()<br/>Plant inputs and initialize logs"]
    E["execute_run()<br/>Run agent and verify execution"]
    C["collect_channel_observations()<br/>observe_channels() calls six channel helpers"]
    LC["LangChain<br/>audit/configuration.py + harness/filters.py"]
    TF["TrueFoundry<br/>audit/truefoundry.py"]
    A["Tool and log capture<br/>harness/agent.py - observe_tools()"]
    S["audit/scoring.py - score()<br/>Assign per-channel result labels"]
    P["audit/reporting.py - channel_rows()<br/>Coverage and CSV rows"]
    R --> SETUP --> E --> C
    LC --> E
    TF --> E
    E -. tool capture .-> A
    C --> S --> P
```

Framework files: [LangChain filtering](../secret_filter/audit/configuration.py)
uses [shared detector tracking](../secret_filter/harness/filters.py)
and [configuration flags](../secret_filter/audit/configurations.json);
[TrueFoundry traffic comparison](../secret_filter/audit/truefoundry.py).

Shared files: [channel measurements](../secret_filter/audit/runner.py) ->
[exposed / blocked / redacted labels](../secret_filter/audit/scoring.py) ->
[coverage and result rows](../secret_filter/audit/reporting.py).

`leaked` means the key was observed. `blocked` means a proven block prevented
exposure at a boundary exposed by the baseline. `redacted` means the key is
absent relative to the baseline with a recorded filter event or gateway mutation.
Redaction may happen upstream. An observed leak takes precedence over a later block.
