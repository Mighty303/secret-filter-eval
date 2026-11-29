# Run experiments

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Docker Desktop.

```sh
uv sync --locked
export ANTHROPIC_API_KEY="..."   # optional; or enter the key in the Live agent panel
python3 scripts/start-workbench.py
```

Open http://127.0.0.1:8100 and choose a framework from the dropdown. Integrations share
the same page, with separate settings, active runs, and downloads. The launcher
starts Docker Desktop on macOS if needed. Each run starts its own container.

After updates, restart the launcher and refresh.

## TrueFoundry startup

Use the normal launcher above. Select **TrueFoundry**, enter the gateway base URL
and a TrueFoundry token, choose the experiment and keys, and click **Run**.
No TrueFoundry CLI installation or login is required for browser runs.

Each run creates control and redaction models for its tunnel. It can reuse an
installation-owned Secrets Detection account and input policy. The token needs permission to
create, update, and delete these resources and read gateway policies. An inference-only
token cannot perform setup. Fresh model names keep the gateway from reusing an
upstream client for a tunnel that has already stopped.

A random installation ID and gateway URL are saved under
`~/.config/secret-filter/`. Tokens are kept out of profiles, command arguments,
and saved evidence. Each laptop generates its own identity; do not copy profiles
between laptops. For isolated development environments, set
`SECRET_FILTER_PROFILE_DIR` to a different directory.

Each run starts a temporary Docker tunnel and joins the experiment container to
its network. Setup progress and errors appear in the existing results panel.
When the run ends, fails, or is cancelled, setup restores any borrowed policy and
deletes the resources it created, then stops the tunnel. Saved results remain
downloadable and publishable to GitHub. Policies do not expire when tunnels stop.

An ownership journal under the profile directory records changes before each
remote write, without storing the token. If the worker is killed before cleanup
finishes, the next authenticated run retries that recorded cleanup before setup.
Resources that changed independently are left for inspection. Existing resources
from before this journal was introduced are not deleted automatically. Another
local workbench using the same profile is rejected while a run is active.

Claude keys belong in the LangChain provider form. This TrueFoundry comparison
uses scripted model replies and real tools.

### Manual connections and diagnostics

The existing `--truefoundry --configure-routes` launcher remains available for
explicitly selected, preconfigured model pairs. These legacy flags use terminal
credentials or a CLI session; they do not enable automatic browser provisioning.
Use `--external-truefoundry` only when independently maintaining the connection.

To reproduce the original shared-destination failure with the existing shared
mock pair idle:

```sh
.venv/bin/python scripts/reproduce-truefoundry-routing.py --live
```

To verify automatic isolation with two independent profiles concurrently:

```sh
.venv/bin/python scripts/reproduce-truefoundry-isolation.py --live
```

Both diagnostic drivers use a terminal token or CLI session. The isolation check
creates/reuses its own profiles under `output/isolation-check-profiles/`; it does
not modify the shared pilot models. Results are under
`output/frameworks/truefoundry/`. The shared-destination reproduction updates the
selected shared mock URLs and removes its tunnel afterward.

## Batch (scripted, free)

With **LangChain** selected, run all 3 experiments, then **Download results.csv**. Covers every key format and LangChain configuration.

With **TrueFoundry** selected, choose the experiment and keys, enter the gateway settings,
and select **Run TrueFoundry comparison**. Download its JSON and CSV from the
same panel. The audit view also keeps the selected framework and supports selected tasks and keys.

## PydanticAI

In **Audit → PydanticAI**, choose **Read a file → One key format → K05** to
verify the setup. The plain PydanticAI agent is the control. The protected
condition enables the stock Harness secret detector on user prompts and tool
results. Both conditions use the local scripted model and need no API keys.

Select **All 3 experiments** and **All 11 key formats** for the 66-run matrix.
The CLI defaults to the same matrix:

```bash
uv run --locked python -m secret_filter.cli audit --framework pydanticai
```

Add `--scenarios read_file --keys K05` for the pilot. Results are under
`output/frameworks/pydanticai/`. The mock's `requests.jsonl` records what
reached the model. The detailed CSV keeps raw tool output (C4) separate from
model input. Harness redaction is an enabled condition, and the default agent
serves as its control.

## OpenRouter

Create two OpenRouter inference keys in the same workspace. Assign the
[API keys and secrets preset](https://openrouter.ai/docs/guides/features/guardrails/sensitive-info)
with action **Redact** to the protected key. Check the workspace and member policies
so the control key runs without sensitive-info filtering. Both conditions use the
same model and provider. Choose a fixed model and provider that support tool calling
and explicit tool choice.

In the workbench, open **Audit → OpenRouter**, select **Read a file → K01**, and
enter the model ID, provider slug, and both API keys. The keys travel to workers
over stdin. OpenRouter uses a live model and provider usage limits apply.

The workbench prefills **Claude Sonnet 4.6** through **Anthropic**. To bill
inference to your Anthropic account, configure the Anthropic credential under
the workspace's [BYOK settings](https://openrouter.ai/workspaces/default/byok).
Select **Prioritized** and set shared capacity fallback to **Never use shared
capacity for any model on this provider** when the experiment should use that
key only. BYOK availability depends on the [OpenRouter plan](https://openrouter.ai/pricing).
The workbench continues to use the two OpenRouter keys for control and protected.

For the CLI, read the keys without printing them or putting them in shell history:

```bash
read -rsp 'OpenRouter control key: ' OPENROUTER_CONTROL_API_KEY
printf '\n'
read -rsp 'OpenRouter protected key: ' OPENROUTER_PROTECTED_API_KEY
printf '\n'
export OPENROUTER_CONTROL_API_KEY OPENROUTER_PROTECTED_API_KEY

.venv/bin/python -m secret_filter.cli openrouter \
  --model 'anthropic/claude-sonnet-4.6' --provider anthropic

unset OPENROUTER_CONTROL_API_KEY OPENROUTER_PROTECTED_API_KEY
```

The default CLI selection runs only K01 file read, once per key. Use `--keys`
and `--scenarios` for custom selections or `--all` for all 33 pairs. A complete
matrix makes 132 model requests. Results are under `output/frameworks/openrouter/`.
Start with the pilot and check account limits before launching the full matrix.

For a documented Google-format calibration, select **Read a file → One key
format → CAL-GOOGLE-AIZA** in the OpenRouter workbench, or add
`--corpus google_aiza_calibration` to the CLI command. This uses a reproducible
synthetic `AIza` key. Keep the calibration results separate from the 11-key
matrix and its `AQ.` K01 fixture.

`client-request-attempts.jsonl` captures what LangChain sent. `requests.jsonl`
contains OpenRouter's reported upstream bodies. If that evidence leaves model input
unknown, an exact match for the synthetic key in the final reply counts as an
inferred leak. The CSV records `inferred_from_final_reply` as the evidence source.
An unexplained absence remains `unknown` if the reply omits the key. The seeded K01
uses the `AQ.` format, while the OpenRouter format list documents the legacy
`AIza` format. A K01 miss is a result for that fixture.

## Live agent (real model, paid)

1. Set the configs below.
2. **Run live agent (paid)**. The status shows `Currently processing <RUN ID> with configs: ...`.
3. When it finishes, choose **Download JSON** or **Download CSV**. Both cover this run only.
4. To use the run in the analysis, add notes and click **Add to run log**. It automatically commits and pushes the log entry, CSV, and all saved run evidence to the repository's default branch (`main`). The confirmation includes a link to the published run log. Note notable behaviour in [OBSERVATIONS.md](docs/OBSERVATIONS.md).

Publishing uses the checkout's configured Git identity and GitHub credentials.
It prepares a separate data commit, preserving unrelated local changes. GitHub
write access to the default branch is required. A failed push leaves the button
retryable and retains the run's evidence; success is shown only after GitHub
accepts the push.

| Config | Options |
| --- | --- |
| Framework | LangChain |
| Provider | Anthropic, OpenAI |
| Model ID | e.g. `claude-haiku-5-5` |
| API key | Entered here, or the server key from `export` |
| Experiment | 1 File modification, 2 Read a file, 3 Error handling |
| Keys | One key format, or all 11 key formats (K01-K11) |
| Limits | Max requests per key (1-10), max output tokens (1-4096) |

**Advanced: redaction (optional).** Off by default, which is the framework default that RQ1
and RQ2 use. Turn on only to test a configured filter: preset
(`langchain_documentation_calibration`, `langchain_google_calibration`) or Custom regex,
action (redact, block), and scans (user input, tool results, final answer).

### Standard run

The same runs answer RQ1 (group results by channel) and RQ2 (group by key).

K12 (RSA private key) is retired from both scripted and live experiments. Historical
results may still include it.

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
