# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

From the project folder:

```sh
uv sync --locked
.venv/bin/python -m secret_filter.cli audit
```

Browser suite:

```sh
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100 and click **Run all checks**.

For experiment results, open **Channel audit**, click **Run full audit**, then **Download results.csv**.

Files: `output/audit-*/`. Stop with Ctrl+C.
