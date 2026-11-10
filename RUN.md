# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

```sh
uv sync --locked
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100. Click **Run all 3 experiments**: file modification, file reading, and error handling. View results or **Download results.csv**.

**Engineering checks** verify the code; run them when developing or diagnosing a problem.

CLI: `.venv/bin/python -m secret_filter.cli audit`
