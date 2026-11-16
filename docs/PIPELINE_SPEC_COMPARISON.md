# Pipeline spec comparison

This document records the calibration export increment. The subsequent local
[audit batch](AUDIT.md) implements the three scenarios, 13 fixtures, explicit
channel observations, and RQ exports described below as next work. It emits this
same shared `result.csv`/campaign contract. C5 memory and comparative default
detectors from other frameworks remain unmeasured.

Compared against *Experiment pipeline spec: secret redaction audit*, November 8,
2026, pages 1-7, supplied as a local PDF. Its example results are illustrative.

| Area | PDF target | Current implementation |
| --- | --- | --- |
| Unit of execution | One scenario x key x framework, with a no-detector baseline. | Three calibration cases, each with none, block, and redact. The agent loop and tools are real; model decisions are scripted. |
| Scenarios | File modification, read file, error. | Prompt calibration, file-read calibration, clean control. Writing and error execution are available tools but are not scripted experiment paths. |
| Keys | K01-K13, including Google API keys for channel calibration. | One synthetic sk- calibration format and a plain placeholder. These are not the PDF's K01-K13 corpus. |
| Detector | Each framework's default secret detector. | LangChain middleware configured with a custom regex from its documentation. This does not measure default credential-format coverage. |
| RQ1 | Model input and C1/C3/C4/C5/C6/C7 observations for each run. | Model-input exposure and raw C4 tool returns are exported. Other channels remain unknown until their observations are implemented. C2 remains excluded. |
| RQ2 | Catch/miss per key and framework across 13 types. | Calibration only; no 13-format catch-rate claim. |
| RQ3 | Prevalence-weighted RQ2 misses. | Not implemented. The older plan proposed disguise robustness instead. |
| Output | A common results table, full run records, raw evidence, and derived RQ tables. | Benchmark campaigns combine all selected batches in one result.csv, with a source manifest, full run records, and archived evidence. Derived RQ tables remain planned. |

The existing agent, mock endpoint, file tools, execution sandbox, request capture,
and filter comparisons can support the new pipeline. Prioritize the result
contract before expanding the experiment matrix or workbench.

## IDs and output added first

`experiment_id` names a stable calibration scenario: `CAL-INPUT`, `CAL-FILE`,
or `CAL-CLEAN`. `CAL-BASELINE` names the standalone placeholder baseline.
`experiment_type` remains the existing CLI sample number. These IDs do not claim
that the PDF's three scenarios are complete.

`run_id` is a fresh `R-<uuid>` for each execution, including each action and
repetition. `batch_id` identifies the original comparison directory;
`campaign_id` identifies the combined benchmark collection. `fixture_id`
identifies the synthetic input values. `baseline_run_id` links each result to
the no-filter execution with matching experiment, source, prompt, input files,
target, and fixture in that batch.

The primary benchmark output is one combined `result.csv` per campaign, covering
all its selected batches. The campaign owns the evidence needed to check that
table:

```text
output/benchmark-<id>/
  result.csv        all included executions x seven channels
  campaign.json     source CSV hashes, run IDs, and actual matrix coverage
  runs/             full records with paths into this campaign
  logs/             archived source batches, requests, replies, and workspace files
```

`benchmark` without arguments runs the currently supported calibration matrix.
Repeated `--batch` arguments collect completed batches into one campaign.
`--campaign` extends an existing campaign's master table. Adding the same batch
again is idempotent. Distinct repetitions remain distinct runs and retain the
baseline pairings from their source batches; collection never pairs unrelated
historical baselines. Missing channel rows, mismatched CSV/JSON records, changed
source CSVs, and duplicate run IDs are rejected before updating the table.

`experiments`, `compare`, and CLI `baseline` retain their batch-level tables as
source evidence. Older CSVs using the same schema before the campaign column are
accepted. Output without structured run records is not guessed or backfilled.
The paid live path is unchanged. Campaign manifests list the observed scenarios,
key types, frameworks, and failed run IDs. The current matrix is explicitly marked
`calibration_only`; a combined table does not establish the full PDF benchmark.

Each CSV contains seven rows per execution, with experiment/run/baseline IDs,
scenario, key identity, framework, detector origin, action, channel, observation
boundary, result, configured inspection, workflow, fixture, errors, and evidence
paths. Full run JSON includes the original prompt and initial file snapshot.
The combined table preserves each source result rather than rescoring it during
collection. Raw evidence is copied into the campaign, and the canonical run
records and result rows point to those archived files.

Only model input and raw C4 returns are scored in this increment. A raw return
can contain a key while its next model request is sanitized: the C4 boundary is
explicitly `raw_tool_return_before_request_filter`. `scan_configured` describes
middleware configuration, not proof that a detector ran at that raw boundary.

The exporter uses these labels:

| Label | Evidence required |
| --- | --- |
| `leaked` | The exact target was observed at the named boundary, including exposure before a later failure or block. |
| `redacted` | A matching valid baseline exposed the target; the redaction run completed without exposing it at that boundary. |
| `not_present` | A matching valid baseline did not contain the target at that measured boundary. |
| `blocked` | A matching valid baseline exposed the target and the configured middleware blocked this execution before exposure there. |
| `unknown` | The channel is unmeasured, baseline pairing is unavailable, or execution/evidence cannot establish absence. |

Baselines pair within one integration. `framework`, `detector_origin`, and `action`
are recorded by the run that performed it rather than inferred from LangChain
middleware, so a second integration cannot borrow LangChain's control, and a
gateway that redacts without local middleware is still labelled `redacted`.
Inspection configuration is still read from the LangChain settings, so gateway
rows report `scan_configured` as unknown until an integration reports its own.

`blocked` and `unknown` extend the PDF's labels so that incomplete observations
cannot become protection findings. Unscanned and leaked can both be true, so
inspection configuration is a separate column. Expected PASS/FAIL values never
decide the exposure label.

## Next work and decisions

1. Build the PDF's three scripted task paths using the existing write, read, and
   execute tools. Capture the actual final answer, tool arguments, memory replay,
   framework logs, and generated artifacts. Keep injected fixture files separate
   from agent-written C7 artifacts and harness evidence separate from framework traces.
2. Add the K01-K13 registry and an explicit default-detector configuration for
   each selected integration. Keep custom-detector results separate. Validate the
   Google fixture independently for every detector before treating it as a common
   RQ1 calibration format; the PDF assumes that all detectors recognize it.
3. Derive `rq1_results.csv` and `rq2_results.csv` from the common results table.
   Define how conflicting outcomes across the three scenarios collapse to one
   key/framework catch result. Require a known detector invocation to distinguish
   a format miss from a channel-placement gap.
4. Implement RQ3 using the PDF's two separate scales: MCP shares total 67.3%,
   while the general rank points total 55. The general score is a rank-weighted
   index, not a measured population leak percentage. Verify the cited weight
   sources before presenting the weighted results as research findings.

The PDF names example integrations but does not give a final framework list or
versioned detector configurations. It lists C5 in its goal but omits it from the
example run JSON. It also needs a rule for whether a block counts as an RQ2 catch.
Those choices should be explicit before freezing the benchmark. Disguise testing
can remain a later extension under this revised RQ3.
