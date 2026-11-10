# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

```sh
uv sync --locked
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100. Choose **Song's formats (12)** and click **Run all 3 experiments**. The JSON panel shows generated keys. Use **Download results.csv** for results.

**Engineering checks** verify the code.

CLI: `.venv/bin/python -m secret_filter.cli audit --corpus song`
