# Secret-filter research

Build one small step, run it, and inspect the result before moving on.

- [Plan](docs/PLAN.md): the single plan and progress checklist.
- [poc/](poc/README.md): the earlier implementation, results, and demo for reference.

Step 1 is implemented: generate synthetic files and read them through a bounded file tool.

```text
experiment.py -> output/step1-.../config.py + .env
             -> read_file() -> printed file contents
```

Run with Python 3.12 or newer; no packages need installing:

```bash
python3 experiment.py
```

The output shows both file reads, the synthetic value `DEMO_API_KEY=synthetic_demo_value`,
and a rejected attempt to read outside the workspace. Each run creates a fresh directory
under `output/` so you can open the files yourself. The demo value is a plain placeholder;
provider-shaped credential fixtures come later.

Run the focused checks:

```bash
python3 -m unittest -v test_experiment
```

`experiment.py` contains the generator, file tool, and demonstration.
`test_experiment.py` checks actual disk reads and file-access limits.
The next step is the local mock HTTP endpoint.

## Development workflow

Use one branch and pull request per step. Include the command that demonstrates the result.
Stop for review after opening the PR. Merge and start the next step only when requested;
do not push development commits directly to `main`.
