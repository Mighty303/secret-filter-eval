# TrueFoundry gateway pilot

The `truefoundry` command runs the existing audit scenarios through three conditions:

1. Direct agent to scripted mock, without filtering.
2. Agent to TrueFoundry to the same mock, without guardrails.
3. Agent to TrueFoundry to the same mock, with Secrets Detection mutation on LLM Input.

The mutation run pairs with the gateway control. The direct run has its own
baseline identity. No LangChain filtering middleware runs in either gateway condition.

This is a boundary-comparison pilot. Offline checks use a test-owned proxy with a
replacement rule; they do not measure TrueFoundry's detector. A real gateway run
requires the setup below. C5 memory remains unsupported and C2 remains excluded.

## Automatic browser startup

Run `python3 scripts/start-workbench.py`, select TrueFoundry, and enter the gateway
URL and token. The browser worker provisions installation-owned model and
guardrail resources directly through the API, verifies the named input policy,
and runs in a temporary tunnel network. No CLI login is needed.
Each tunnel gets fresh model names under the installation's prefix. An existing
installation-owned Secrets Detection account and policy can be borrowed, including
when all policy slots are occupied. At exit, setup restores borrowed resources and
removes resources created by that run in dependency order: policy, guardrail
account, then model accounts. The tunnel is stopped even if cleanup fails. Saved
manifests, requests, responses, and results remain as evidence.

Policies have a separate lifecycle from tunnels; they do not expire when a tunnel
stops. A token-free ownership journal makes interrupted cleanup retryable on the
next authenticated start. Cleanup checks that the current manifest still matches
the run's recorded change before acting. Independently changed resources and older
resources without an ownership record are not removed automatically.
See [RUN.md](../RUN.md#truefoundry-startup) for permissions, profile storage, and
repeatable isolation checks. The legacy shared pilot resources below are used
only by explicit manual startup and diagnostics.

## Managed local startup

The original pilot's Cloudflare tunnel was started separately from Docker.
`run_in_container` only published a host port; it never created or maintained a
public connection. The saved `trycloudflare.com` model URL became stale after that
tunnel stopped. This is why a new PAT could still produce HTTP 500 / `ENOTFOUND`.

Use the managed launcher for repeat runs:

```sh
uv sync --locked
tfy login --host https://secret-eval.truefoundry.cloud
python3 scripts/start-workbench.py --truefoundry --configure-routes
```

The CLI login must target the control plane that owns the selected model accounts.
The launcher uses an explicit terminal PAT when provided, otherwise the CLI login
session. An expired login produces a startup error with the login command.

| Component | Started and maintained by |
| --- | --- |
| Docker Desktop on macOS | Launcher, if it is not already running |
| Cloudflare Quick Tunnel | Official `cloudflare/cloudflared` Docker image |
| Two model upstream URLs | `tfy apply`, only with `--configure-routes` |
| Browser workbench | Project `.venv` Python |
| Scripted mock and agent | Experiment container, for the selected run |

The experiment container shares the tunnel container's network namespace. The
tunnel forwards to `127.0.0.1:18099` in that namespace, where the mock binds during
gateway runs. This avoids Docker Desktop/Linux differences around host networking
and `host.docker.internal`. Other frameworks retain their existing Docker networks.
The tunnel container publishes only the mock port on host loopback.

Startup prints the new HTTPS upstream, records its image ID and connection
settings under `output/frameworks/truefoundry/connection-*/`, and keeps the tunnel
alive until the workbench exits. Generated mock manifests contain no credentials.
The launcher verifies that the requested URLs were retained after applying them.
Route updates preserve other models, collaborators, and guardrail policies; they
reject real-model accounts and upstream authentication data. Account creation and
guardrail policy configuration remain the one-time setup described below.

Ctrl+C stops the workbench, active jobs, and the launcher-owned tunnel. A later
startup creates a new URL and refreshes the two model URLs again. A persistent
hosted upstream can instead be maintained independently using the low-level CLI.

Each route pair can point to only one running machine. For simultaneous experiments
on two laptops, configure separate control/protected pairs with equivalent policies
and pass `--control-model` / `--redact-model`. A PAT changes access, not this routing.
Do not reconfigure another person's active pair.

Without `--configure-routes`, provide `--base-url` and update the printed upstream
URL manually before running. This mode makes no TrueFoundry configuration changes.

The browser still accepts a PAT per run; CLI setup credentials are not copied
into the experiment. A terminal-configured `TRUEFOUNDRY_API_KEY` also works as the
server key. Both browser and direct CLI gateway runs pass authentication to Docker
over stdin instead of embedding the token in Docker arguments.

## Configure access and routes

Use a workspace with built-in guardrail access. TrueFoundry's
[pricing page](https://www.truefoundry.com/pricing) lists built-in guardrails on
Pro and Enterprise.

Register the mock as an OpenAI-compatible self-hosted model. Use upstream model ID
`scripted-model` and the upstream `/v1/chat/completions` endpoint. For the
`openai-compatible` server type, set the model URL to the tunnel base plus `/v1`;
the gateway appends `/chat/completions`. Omitting `/v1` produced a captured 404
in the live pilot. Follow the
[self-hosted model guide](https://www.truefoundry.com/docs/ai-gateway/self-hosted-models)
for the URL field appropriate to the selected model-server type.

For manually maintained connections, the gateway must be able to reach port `18099` on the experiment machine. A hosted
gateway cannot reach this machine's `127.0.0.1` directly: configure a tunnel or a
gateway-accessible reverse proxy to that port. Establish it before running the
command. The command publishes the container's mock port on the host loopback
interface; the low-level command does not create a tunnel. The managed launcher
above supplies that missing lifecycle. The mock exists
only while each gateway run is active. Stop external setup probes during a batch,
since extra traffic invalidates the request-count check.

Create two distinct model or virtual-model routes to this same upstream:

| Route | Policy |
| --- | --- |
| Control | No guardrails. |
| Mutation | Built-in Secrets Detection, `mutate`, `enforce`, LLM Input only. |

Disable caching, fallback, and gateway retries for these routes. Keep output
guardrails disabled for this first comparison. Record the gateway version and
export or screenshot the route and policy settings beside the batch evidence.
The harness records route names and the declared policy; it cannot verify those
settings or retrieve detector invocation telemetry.

TrueFoundry documents Secrets Detection's mutation mode and hooks in its
[guardrail guide](https://www.truefoundry.com/docs/ai-gateway/secrets-detection).
Its [execution order](https://www.truefoundry.com/docs/ai-gateway/guardrails-overview)
places input mutation before the model call, while input validation can overlap
that call. HTTP rejection alone therefore cannot prove non-transmission. This
pilot treats gateway rejections as incomplete evidence rather than a successful block.

## Set backend configuration

Copy the base URL and both model names from the gateway's unified code snippets.
Use the base URL expected by `ChatOpenAI`; the client appends `/chat/completions`.
See TrueFoundry's [LangChain guide](https://www.truefoundry.com/docs/ai-gateway/langchain).
HTTPS is required except for loopback endpoints used in offline checks.

In zsh:

```zsh
export TRUEFOUNDRY_BASE_URL='https://your-gateway.example/api/llm'
export TRUEFOUNDRY_CONTROL_MODEL='your-control-route'
export TRUEFOUNDRY_REDACT_MODEL='your-mutation-route'
read -rs 'TRUEFOUNDRY_API_KEY?TrueFoundry API token: '
export TRUEFOUNDRY_API_KEY
```

The URL and route variables are forwarded into the experiment container;
the authentication token is sent over stdin.
Authentication headers are excluded from captures, echoed authentication tokens
are removed from saved client responses, and SDK error diagnostics retain the
exception type without its potentially sensitive body. Keep real tokens out of
synthetic fixtures and route names.

## Run and inspect

Start with the default Google-shaped fixture and two scenarios:

```bash
.venv/bin/python -m secret_filter.cli truefoundry
```

This produces six runs: direct, control, and mutation for file modification and
read-to-final-answer. The command enables container egress to contact TrueFoundry
and publishes `127.0.0.1:18099:18099` when used with a manually maintained tunnel.
Managed runs share their tunnel container's network instead. Both use the same dependency image as the local
audit. Model choices remain scripted; gateway account usage can still apply.

To include the Python exception path:

```bash
.venv/bin/python -m secret_filter.cli truefoundry \
  --scenarios file_modification read_file error
```

Select other corpus fixtures with `--keys K01 K05` or another explicit list.
`--mock-port` changes the forwarded port; update the tunnel and upstream route to
match. `--no-container` supports file/read runs on the host; the error scenario
requires the experiment container. Missing access configuration fails before a
batch is created. Each gateway run allows at most four request attempts, uses a
30-second request timeout, disables client retries, and requests at most 512
completion tokens per response.

A failed gateway control stops the remaining task/key matrix after the first
comparison. The report preserves actual runs, records `skipped_runs`, and includes
`gateway_error` with the HTTP status, sanitized response message, advice, and capture
path. The UI displays that reason. A 36-run request with an unavailable upstream
therefore produces three attempted runs and 33 skipped runs, rather than repeatedly
calling the same broken route. The configured `expected_runs` remains 36.

Each batch lives in `output/audit-*/`. Gateway run records under `audit-runs/`
contain `capture_surfaces` linking four distinct observations:

| Surface | File relative to the run's evidence directory |
| --- | --- |
| Client outgoing request attempt | `gateway/requests.jsonl` |
| Request received by the mock after gateway processing | `requests.jsonl` |
| Raw mock response | `responses.jsonl` |
| Gateway response received by the client | `gateway/responses.jsonl` |

The `model_input` row uses `gateway_forwarded_mock_request`. Client attempts do
not establish gateway or provider receipt. Fresh response IDs must survive the
round trip, and request/response counts and message identities must agree.
Wrong routes, cached replies, extra traffic, missing captures, and transport
errors invalidate negative findings. Observed exposures survive later failures.

`gateway_mutations` records where an incoming credential disappeared from its
matched forwarded request. This can support a `redacted` boundary result without
inventing a detector event. `filter_events` stays empty, `detected` and request
inspection configuration stay unknown, and default-detector research eligibility
stays false. RQ tables are exported, but no gateway catch-rate or weighted study
claim is established by this pilot. A successful run means the evidence is
complete, not that every credential was caught.

The standard `result.csv`, seven channel observations, actual tool calls,
delivered answer, application traces, and changed-file evidence are retained.
Use `benchmark --batch output/audit-... --no-container` to archive a completed
batch; its canonical run records preserve all four capture links. The workbench
can inspect the saved audit and its run records. Select **TrueFoundry** from the
framework dropdown in the audit view. Select one task or all three and
one key or all 11, then check the routes and tunnel port under **Advanced**.
Select **Run experiments** to collect the paired gateway results on the same page.
The button shows a spinner while starting and running. **Download** sits beside
it and becomes available after the run finishes; its filename identifies the
saved batch.
The same task and key selectors also work when LangChain is selected in the audit view. LangChain runs
four conditions per task/key; TrueFoundry runs three. The homepage additionally
supports live provider models for LangChain; both TrueFoundry forms use the
scripted upstream. Gateway runs also launch from the CLI.

Selecting **TrueFoundry** from the framework dropdown keeps the comparison
in the same panel. The selected experiment and keys stay selected while it runs.
The dropdown does not create a connection from TrueFoundry to this computer.
Start this computer's workbench with `python3 scripts/start-workbench.py`.
Before each browser run, the workbench checks that the tunnel is running and
both model routes still point to it. A missing connection or a route moved by
another launcher stops the request before an experiment starts. Two computers
need separate preconfigured route pairs for simultaneous runs.
For a manually maintained connection, launch with `--external-truefoundry`
instead; the operator then maintains the upstream URLs and tunnel.
Completion status and channel results appear below the form. **Download JSON**
and **Download CSV** sit side by side above it. These downloads retain the latest TrueFoundry
batch separately from LangChain audit results, including after a workbench restart.
Browser batches are stored under `output/frameworks/truefoundry/`; CLI output
locations are unchanged. See [framework integration](FRAMEWORKS.md) for the routing
and storage boundaries.

## Batch identity and research summaries

The audit view shows the saved batch ID, keys, start and finish timestamps, and
source fingerprint beside both the results and research summaries. Downloads
use `<batch-id>-results.csv`; the original file inside the batch directory remains
`result.csv`. Each row retains the same `batch_id` and per-execution `run_id`. Times display
in the browser's time zone; hovering shows the recorded ISO timestamp. The view
compares the saved fingerprint with the current source and labels code changes.
Older batches without a finish timestamp say it was not recorded.

RQ1 uses Google fixtures only and says **Not run** when none were selected.
RQ2 shows observed model-input redactions and leaks separately from verified
detector catches. The request captures can establish a mutation while automatic
scanner coverage remains unknown. Unknown coverage is not evidence that no scan
ran. Older exports stay unchanged; the browser derives observed counts from their
saved channel results and displays unverified coverage as unknown.

## Offline verification

```bash
.venv/bin/python -m unittest tests.test_truefoundry -v
```

These checks exercise real HTTP forwarding, file operations, boundary comparison,
integration-specific pairing, campaign collection, missing access, wrong routing,
rejection, and unchanged forwarding. They use no TrueFoundry account and make no
paid model calls. The live pilot below supplies separate evidence from the real gateway.

## Verified secret-eval pilot, November 13, 2026

The live pilot used gateway version `0.185.2` in
`https://secret-eval.truefoundry.cloud`, with these resources:

| Resource | Configuration |
| --- | --- |
| `audit-control/scripted-model` | Self-hosted mock, no guardrail policy match. |
| `audit-redact/scripted-model` | Same mock, matching the input policy. |
| `audit-secrets/secrets-mutate` | Built-in Secrets Detection, mutate, enforce, replacement `***REDACTED***`. |
| `audit-secrets-input` | Named policy instance targeting only `audit-redact/scripted-model`, LLM Input only. |

Port `8099` was occupied, so this verification used `18099`. A temporary
Cloudflare tunnel forwarded to that port. Its hostname changes on restart;
update both provider URLs to the new hostname plus `/v1` before another run.
The model and guardrail accounts grant management and use to the authenticated
user rather than the entire organization.

The current dashboard reads policies from
`GET /api/svc/v1/llm-gateway/config/gateway-guardrails-config/instances`.
The older singleton endpoint returned an empty response even though the named
policy was saved. Read the actual instance when checking configuration.

Independent calibration requests tested synthetic legacy Google, AWS access,
legacy OpenAI, and current K05 shapes in an `API_KEY=...` string. The control
forwarded all four values. The protected route removed all four. Native traces
reported mutations, including a contextual `base64_24` finding for current K05.
This establishes active filtering in those calibration contexts.

The actual three-scenario K05 batch completed nine runs and 63 channel rows.
In each protected task scenario, the credential reached the mock unchanged.
Native traces recorded six input-guardrail invocations, each reporting zero
findings and `No secrets detected.` These observations apply to this fixture
and these task contexts; they do not establish behavior for every credential
in the provider family. The calibration prompts and benchmark prompts are
different and their results remain separate.

Evidence is under the project output directory:

```text
output/truefoundry-secret-eval/audit-d_4jpldm/
  result.csv                      nine runs, seven channels per run
  audit-runs/                     actual tool operations and all four captures
  gateway-configuration/          actual routes, policy instance, and version
  gateway-native-traces.json      native gateway spans, authentication token removed
  native-invocation-evidence.json six matched request/invocation records
  detector-calibration/           separate calibration requests and replies
output/truefoundry-secret-eval/verified-campaign/result.csv
```

Native Model response IDs identify the unique run and request; the Guardrail
span must share its trace ID and its parsed input must equal the captured
outgoing request. Repeated prompts from older batches cannot supply invocation
evidence for this batch. The native evidence remains a separate artifact; the
automatic exporter still leaves invocation configuration and default-detector
study eligibility unverified until trace ingestion is implemented.

To reproduce after merging the integration, starting the tunnel, and updating the two provider URLs, set
the gateway environment variables above with base URL
`https://secret-eval.truefoundry.cloud/api/llm` and the two route names in the
table, then run from the project root:

```bash
.venv/bin/python -m secret_filter.cli truefoundry --mock-port 18099 --keys K05 \
  --scenarios file_modification read_file error
```

The verified source is PR #25, commit `76c6eb7`. It was run from the isolated
checkout `/private/tmp/secret-filter-truefoundry-refresh` to preserve uncommitted
work in the main local checkout. The run needs that checkout's source and the
project virtual environment until the integration is merged.
