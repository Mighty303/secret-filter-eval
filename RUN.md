# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

From the project folder, install dependencies and run all local experiments:

```sh
uv sync --locked
.venv/bin/python -m secret_filter.cli audit
```

Results are saved in `output/audit-*/`.

To view results in your browser:

```sh
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100/audit. Stop with Ctrl+C.

[More options](docs/AUDIT.md)
