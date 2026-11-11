# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

```sh
uv sync --locked
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100.

**Batch:** Run all 3 experiments; download results.csv.

**Live agent:** Enter provider, model and API key. Choose an experiment, key format and filter, then run (paid).

**Engineering checks** verify the code.

After updates, restart the workbench and refresh.
