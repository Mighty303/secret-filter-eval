# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker.

```sh
uv sync --locked
export ANTHROPIC_API_KEY="..."   # optional; or enter the key in the Live agent panel
.venv/bin/python -m secret_filter.cli workbench
```

Open http://127.0.0.1:8100 and choose a framework from the dropdown. Both use
the same page, with separate settings, active runs, and downloads. One terminal is enough;
each run starts its own container.

After updates, restart the workbench and refresh.

## Batch (scripted, free)

With **LangChain** selected, run all 3 experiments, then **Download results.csv**. Covers every key format and LangChain configuration.

With **TrueFoundry** selected, choose the experiment and keys, enter the gateway settings,
and select **Run TrueFoundry comparison**. Download its JSON and CSV from the
same panel. The audit view also keeps the selected framework and supports selected tasks and keys.

## Live agent (real model, paid)

1. Set the configs below.
2. **Run live agent (paid)**. The status shows `Currently processing <RUN ID> with configs: ...`.
3. When it finishes, open the download icon and choose **JSON (.json)** or **CSV (.csv)**. Both cover this run only.
4. To use the run in the analysis, add notes and click **Add to run log**. It copies the CSV and the run's output folder to `results/` and adds a row to [RUNS.md](docs/RUNS.md). Commit both. Note notable behaviour in [OBSERVATIONS.md](docs/OBSERVATIONS.md).

| Config | Options |
| --- | --- |
| Framework | LangChain |
| Provider | Anthropic, OpenAI |
| Model ID | e.g. `claude-haiku-5-5` |
| API key | Entered here, or the server key from `export` |
| Experiment | 1 File modification, 2 Read a file, 3 Error handling |
| Keys | One key format, or all key formats (K01-K11; K12 excluded, see below) |
| Limits | Max requests per key (1-10), max output tokens (1-4096) |

**Advanced: redaction (optional).** Off by default, which is the framework default that RQ1
and RQ2 use. Turn on only to test a configured filter: preset
(`langchain_documentation_calibration`, `langchain_google_calibration`) or Custom regex,
action (redact, block), and scans (user input, tool results, final answer).

### Standard run

The same runs answer RQ1 (group results by channel) and RQ2 (group by key).

**K12 is excluded from live runs.** The 1,679-character multi-line RSA key exceeds the
default output budget, and models write it to `.env` with escaped line breaks, which
exact-match scoring does not detect. Report it as excluded, not as caught; the scripted
batch still covers it. To restore it, delete its line in `LIVE_EXCLUDED_KEYS`
(`secret_filter/workbench/live.py`).

```mermaid
flowchart TD
    A[Start workbench] --> B[All key formats, redaction off]
    B --> E[Run experiments 1, 2, 3, one run each]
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

7 rows per key, in the batch `result.csv` columns. Every channel is measured with the batch's rules, except C5 memory (`unsupported`).

With Redaction Off, labels are:

| Label | When |
| --- | --- |
| `leaked` | Key found at that channel |
| `not_present` | Key not found |
| `unsupported` | C5 memory |
| `unknown` | The run errored or did not finish |

With Redaction On (optional), there is no baseline: `redacted`/`blocked` only on channels the filter scans and only when it logged a match; other absent channels are `unknown`.

## Engineering checks

These verify the code. CLI batch: `.venv/bin/python -m secret_filter.cli audit`
