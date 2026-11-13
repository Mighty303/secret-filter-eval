# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

```sh
uv sync --locked
export ANTHROPIC_API_KEY="..."   # optional; or enter the key in the Live agent panel
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100. One terminal is enough; each run starts its own container.

After updates, restart the workbench and refresh.

## Batch (scripted, free)

Run all 3 experiments, then **Download results.csv**. Covers every key format and configuration.

## Live agent (real model, paid)

1. Set the configs below.
2. **Run live agent (paid)**. The status shows `Currently processing <RUN ID> with configs: ...`.
3. When it finishes, use **Download live JSON** or **Download `<RUN ID>`-results.csv**. Both cover this run only.
4. To use the run in the analysis, pick the RQ, add notes, and click **Add to run log**. It copies the CSV to `results/` and adds a row to [RUNS.md](docs/RUNS.md). Commit both.

| Config | Options |
| --- | --- |
| Framework | LangChain |
| Provider | Anthropic, OpenAI |
| Model ID | e.g. `claude-haiku-5-5` |
| API key | Entered here, or the server key from `export` |
| Experiment | 1 File modification, 2 Read a file, 3 Error handling |
| Keys | One key format, or all 12 (K01-K12) |
| Redaction | Off (framework default) for RQ2; On for RQ1 |
| Preset (On) | `langchain_documentation_calibration`, `langchain_google_calibration`, Custom |
| Detector (On) | Preset regex, or your own for Custom |
| Action (On) | Redact, Block |
| Scan (On) | User input, Tool results, Final answer |
| Limits | Max requests per key (1-10), max output tokens (1-4096) |

### Standard runs

```mermaid
flowchart TD
    A[Start workbench] --> B{Which RQ?}
    B -->|RQ2 format coverage| C[Redaction Off, all 12 keys]
    B -->|RQ1 channel coverage| D[Redaction On, Google preset, K01]
    C --> E[Run experiments 1, 2, 3, one run each]
    D --> E
    E --> F[Status shows Currently processing RUN ID]
    F --> G[Download RUN ID-results.csv]
    G --> H[Add to run log]
    H --> I[Post-processing]
```

### Output

Saved in `output/<RUN ID>/`, one folder per key. Run ID: `LIVE-<experiment>-<UTC time>Z`, e.g. `LIVE-read_file-20261113T004500Z`.

| Column | Value |
| --- | --- |
| `batch_id` | Run ID |
| `run_id` | `<RUN ID>-K01` |
| `experiment_id` | `LIVE-read_file-K01` |

7 rows per key, in the batch `result.csv` columns. Only `model_input` and `C4_tool_output` are measured; the rest are `unknown`.

Live runs have no baseline, so labels mean:

| Label | When |
| --- | --- |
| `leaked` | Key seen at that channel |
| `not_present` | Not seen, with Redaction Off (or at C4, which is before any filter) |
| `redacted` / `blocked` | Not seen, and the filter logged a match |
| `unknown` | Errors, incomplete runs, or unmeasured channels |

## Engineering checks

These verify the code. CLI batch: `.venv/bin/python -m secret_filter.cli audit`
