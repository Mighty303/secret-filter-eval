# Secret-filter research

Build one small step, run it, and inspect the result before moving on.

- [Plan](docs/PLAN.md): the single plan and progress checklist.
- [Test axes and cases](docs/TESTS.md): current coverage and planned research comparisons.
- [poc/](poc/README.md): the earlier implementation, results, and demo for reference.

Steps 1 and 2 are implemented. They run separately; step 3 will connect the agent and file tool to the mock endpoint.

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
  -d '{"model":"mock-model","messages":[{"role":"user","content":"DEMO_API_KEY=synthetic_demo_value"}]}'
```

```text
curl -> secret_filter/mock_server.py -> print received body
                                    -> output/step2-.../requests.jsonl
                                    -> fixed reply: "Mock reply received."
```

Terminal A prints the request unchanged, including the synthetic value. Terminal B
receives JSON containing the fixed reply. The server prints the log path at startup;
open that file to inspect the saved request. Send another request to append a record.
Stop with Ctrl+C. Restarting creates a fresh directory and preserves earlier logs.

Each JSONL record has a request ID, method, path, and `body` containing the original
request text, including whitespace. Invalid JSON is saved before returning HTTP 400.
Non-UTF-8 bodies are preserved as `body_base64` with `body: null`.

This server runs only on `127.0.0.1`. It checks a nonempty model string and message
list, but does not implement a full provider API. Unknown POST routes return 404;
GET on the endpoint returns 405. Streaming and chunked requests are unsupported.
There is no agent, filtering, or automatic leak scoring yet.

## Checks and files

Run all current checks:

```bash
python3 -m unittest discover -s tests -v
```

`secret_filter/experiment.py` contains the generator, file tool, and demonstration.
`secret_filter/mock_server.py` contains the endpoint and request capture.
`tests/test_experiment.py` checks file access.
`tests/test_mock_server.py` checks actual local HTTP requests.
Generated files and logs stay in `output/` at the project root.

## Development workflow

Use one branch and pull request per step. Keep the PR description concise and link to
PR comments containing how to run, test coverage, and actual captured outputs in
collapsible `<details>` sections. Include relevant responses, status codes, saved log
records, and full test output; identify the tested commit. Clearly separate observed
output from expected behavior; a passing-test summary alone is insufficient.
Stop for review after opening the PR. Merge and start the next step only when requested;
do not push development commits directly to `main`.
