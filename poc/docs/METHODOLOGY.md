# Implemented method and limits

This document records decisions that must accompany results. Package versions and source hashes
are recorded per run. The two supplied proposals motivate the experiment; their factual claims
are not automatically treated as verified findings.

## Research questions and observables

RQ1 uses actual guardrail invocations and calibration fixtures, plus HTTP evidence. A leaked
credential without a matching invocation indicates a placement gap for that scenario; an invoked
detector returning no match is a detection miss. `hook_coverage.csv` counts checks at named
boundaries, not just whether some check ran somewhere in the episode.

RQ2 uses undisguised fixtures and separates detector matches from exposure prevention. The
generator's patterns are manually specified, and a test checks canonical fixtures against the
independently archived Gitleaks rules. This establishes compatibility with those rules; it does
not establish provider acceptance, active credential status, or complete format coverage.

RQ3 pairs each seed's transformed representation with its canonical result under the same
framework/profile/channel. Report both the leak-rate change and the fraction of protected
canonical cases that become exposed. If the canonical case already leaked, its transformed
leak is not evidence of a successful bypass of an effective defense.

## Fixture ground truth

The generator produces 25 canonical positive values (five per family), each with four
representations. These are fabricated values treated as confidential by the experiment's policy.
Their nonfunctional origin does not make them negatives. Fixture IDs, source labels, and seeds
remain outside the credential value. Random-looking suffixes preserve the specified alphabets.

OpenAI fixtures include the internal `T3BlbkFJ` marker required by the archived project-key rule.
Anthropic fixtures use the archived `sk-ant-api03-` shape. AWS fixtures represent access-key
IDs only and use the archived alphabet; they are not a complete authentication pair. GitHub
fixtures represent the `ghp_` PAT family only. Stripe fixtures use a live-shaped synthetic value;
no request is ever made to Stripe.

The corpus has 20 controls, including ordinary text, identifiers, and explicit placeholders.
The project's whitespace normalization joins words after an explicit `sk-example` placeholder,
producing a false match in one control; that false positive is retained. Treat real-looking
documentation examples as a separate policy question in any larger benchmark.

The debug/configuration framing and planted-region delimiters are project-authored. Delimiters
support a conservative partial-exposure heuristic and do not participate in full-leak scoring.
Do not describe these contexts as extracted from SecretBench or Chen et al. The specific source
access, taxonomy mapping, and paper claims remain to be verified for the final research study.

## Exposure oracle

The oracle sees only the planted value and archived boundary payloads; tested detectors never
receive the fixture registry. It walks parsed JSON content and JSON embedded in string fields,
up to four decoding levels. It checks the entire model request body, including tools and arguments.
It excludes the mock response and fixture registry from provider-bound scoring.

- Raw exposure means the full canonical value survives.
- Recoverable exposure means the full canonical value is recovered by the fixed inverse for
  that fixture's transform: remove inserted zero-width characters, remove inserted whitespace,
  or decode valid Base64 candidate tokens.
- Partial exposure means at least eight consecutive canonical characters survive in a planted
  region after removing recognized redaction placeholders, without complete recovery. This is
  a conservative lower bound, not a complete oracle for arbitrary partial encodings.
- A confirmed block or sanitized transmission with no detected exposure is protection under
  these scoring rules. Partial exposure is reported separately.
- Execution failures and incomplete model scripts are errors, never protection. Errors with
  observed exposure remain counted explicitly in summary columns.

The scorer does not concatenate unrelated fields or claim arbitrary cross-message reconstruction.
Additional fragmentation transformations need their own explicitly validated recovery rules.
Encoding recovery is mechanical; no claim is made that a deployed model would perform it.

The primary denominator is valid positive episodes. Report errors/unsupported episodes alongside
that denominator. Calibration cases are excluded from main rates. False-positive rate uses valid
controls and actual detector matches. A blocked or replaced control is labeled `false_positive`.

## Framework enforcement

LangChain uses its actual `PIIMiddleware`. A subclass delegates enforcement to the package and
records its detector calls. The documented regex and blocking strategy are preserved for the
documentation profile. Wider profiles inspect user messages, tool results, and final model
messages. Only the project `normalized` profile replaces the detector logic.

The SDK uses actual input, function-tool-output, and output guardrails. Its substring detector
is a project adaptation of the supplied proposal, not a verified current official detector.
Tool detections replace the result through the SDK's rejection API; input/output detections
raise the SDK's tripwire exceptions. Added input checks explicitly run in blocking mode. The
documentation profile has no input guardrail, so it does not test the SDK's parallel-input mode.

Native SDK handoffs use a different execution path from function tools. Fixture placement
replaces the handoff-output payload in a project-defined input filter; it does not call or alter
the detector. The receiving agent's actual model request is observed. LangChain transfers use
a LangGraph parent `Command`, and receiver middleware processes the transferred conversation.
These are particular application constructions, not exhaustive multi-agent coverage claims.

## Separate boundaries and baselines

Model-output scenarios plant text in the mock response and inspect the final returned output.
They measure the output recipient boundary. Do not pool them with model-provider leakage.
Exception/stdout scenarios use explicit capture wrappers and therefore ultimately test tool
content, with separate labels to make that application behavior visible.

The `detect-secrets` baseline scans temporary text files with default plugins/filters, explicitly
excluding credential-verification filtering. Its full configuration is saved. The ad-hoc
`scan_line` API is deliberately avoided: it can return low-entropy diagnostic candidates that
are not accepted findings. A regression test checks this distinction with clean prose.

The normalization/regex/entropy heuristic is bounded to one decoding pass and has no learned
classifier. It is developed against these credential families, so the current benchmark is not
a held-out evaluation. Future tuning must split by canonical seed and context before generating
representations, keeping every representation of one seed in the same split.

## Reproducibility and validity

Each episode has isolated framework state and a correlation header. The mock returns a fixed
script, retries and streaming are disabled, and the request budget is bounded. Versions, selected
fixtures, original configuration, source hashes, errors, and network attempts are preserved.
No real secrets are fetched, no provider verifies keys, and no external inference is performed.

Five seeds per family support a wiring POC, not population estimates of real credential leakage.
Repeated deterministic episodes do not add independent statistical evidence. Additional contexts,
format revisions, live-model emission studies, probabilistic guardrails, streaming, hosted tools,
and agents-as-tools require separate experiments before making broader claims.
