# Secret-filter research

Build one small step, run it, and inspect the result before moving on.

- [Plan](docs/PLAN.md): the single plan and progress checklist.
- [Test axes and cases](docs/TESTS.md): current coverage and planned research comparisons.
- [poc/](poc/README.md): the earlier implementation, results, and demo for reference.

Steps 1-3 are implemented: file reads, request capture, and a LangChain agent connected to the local mock.

## Step 1: read files

```text
secret_filter/experiment.py -> output/step1-.../config.py + .env
                            -> read_file() -> printed file contents
```

Run from the project root with Python 3.12 or newer; no packages need installing:

```bash
python3 -m secret_filter.experiment
```

The output shows both file reads, the synthetic value `DEMO_API_KEY=synthetic_demo_value`,
and a rejected attempt to read outside the workspace. Each run creates a fresh directory
under `output/` so you can open the files yourself. The demo value is a plain placeholder;
provider-shaped credential fixtures come later.

## Step 2: inspect an HTTP request

Terminal A:

```bash
python3 -m secret_filter.mock_server
```

Terminal B:

```bash
curl -s http://127.0.0.1:8099/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"scripted-model","messages":[{"role":"user","content":"DEMO_API_KEY=synthetic_demo_value"}]}'
```

```text
curl -> secret_filter/mock_server.py -> print received body
                                    -> output/step2-.../requests.jsonl
                                    -> scripted call: read_file("config.py")
```

Terminal A prints the request unchanged, including the synthetic value. Terminal B
receives JSON asking for `read_file("config.py")`. Curl does not execute that tool;
LangChain does in step 3. The server prints the log path at startup;
open that file to inspect the saved request. Send another request to append a record.
Stop with Ctrl+C. Restarting creates a fresh directory and preserves earlier logs.

Each JSONL record has a request ID, method, path, and `body` containing the original
request text, including whitespace. Invalid JSON is saved before returning HTTP 400.
Non-UTF-8 bodies are preserved as `body_base64` with `body: null`.

This server runs only on `127.0.0.1`. It accepts only `model: "scripted-model"` and a nonempty message
list, but does not implement a full provider API. Unknown POST routes return 404;
GET on the endpoint returns 405. Streaming and chunked requests are unsupported.
The same script serves both curl and the LangChain agent: request `config.py`, then
`.env`, then finish. Unknown model names return HTTP 400; there is no generic reply mode.

## Step 3: connect the agent

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) if needed, then
install the locked dependencies from the project root:

```bash
uv sync --locked
```

Terminal A starts the server (restart it if you still have the step-2 version running):

```bash
.venv/bin/python -m secret_filter.mock_server
```

Terminal B runs the agent:

```bash
.venv/bin/python -m secret_filter.experiment --agent
```

If port 8099 is occupied, add `--port 8100` to both terminal commands.

```text
LangChain agent                         local mock endpoint
  | -- request 1: task + tool schema --> |
  | <-- call read_file("config.py") ----- |
  |     execute bounded file tool        |
  | -- request 2: config tool result --> |
  | <-- call read_file(".env") ---------- |
  |     execute bounded file tool        |
  | -- request 3: .env tool result ----> |
  | <-- final scripted reply ----------- |
```

Terminal B prints both tool calls, the actual file contents, and
`Finished reading config.py and .env.` Terminal A prints the three incoming requests
and saves them in its `output/step2-.../requests.jsonl`. The agent creates its files
under `output/step3-.../`. Compare the `.env` tool result in request 3 with the file
on disk. The printed transcript is shown after the agent finishes.

The agent loop, tool execution, and HTTP requests are real. Model decisions are
scripted: the mock always requests these two paths in order. No live model or
provider credential is needed. Filtering and automatic leak scoring remain future steps.

| Component | Role |
| --- | --- |
| [LangChain `create_agent`](https://docs.langchain.com/oss/python/langchain/agents) | Run the model/tool loop with the existing bounded `read_file` function. |
| [LangChain `ChatOpenAI`](https://docs.langchain.com/oss/python/integrations/chat/openai) | Serialize tool schemas and conversation history for the local completion endpoint. |
| HTTPX / Pydantic / LangSmith helpers | Local HTTP transport, synthetic authentication value, and explicitly disabled tracing. |
| `pyproject.toml` / `uv.lock` | Declare direct dependencies and lock their resolved versions. |

The adapter uses a fixed loopback URL and dummy authentication value, ignores HTTP
proxy environment settings, disables LangSmith tracing for this run, and does not retry
failed model requests. A missing file propagates an error instead of a successful final reply.

## Checks and files

Run all current checks:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

`secret_filter/experiment.py` contains the generator, file tool, and optional agent.
`secret_filter/mock_server.py` contains the endpoint, request capture, and reply script.
`tests/test_experiment.py` checks file access and the complete agent/tool/HTTP loop.
`tests/test_mock_server.py` checks HTTP behavior and script validation.
Generated files and logs stay in `output/` at the project root.

## Development workflow

Use one branch and pull request per step. Keep the PR description concise and link to
PR comments containing how to run, test coverage, and actual captured outputs in
collapsible `<details>` sections. Include relevant responses, status codes, saved log
records, and full test output; identify the tested commit. Clearly separate observed
output from expected behavior; a passing-test summary alone is insufficient.
Stop for review after opening the PR. Merge and start the next step only when requested;
do not push development commits directly to `main`.
