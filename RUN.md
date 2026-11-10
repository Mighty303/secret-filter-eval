# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

```sh
uv sync --locked
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100. Click **Run all 3 experiments**. The JSON panel shows the 12 default key formats. Use **Download results.csv** for results.

**Engineering checks** verify the code.

CLI: `.venv/bin/python -m secret_filter.cli audit`

After code updates, restart the workbench and refresh the page.
