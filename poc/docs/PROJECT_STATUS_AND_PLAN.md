 **Secret Filter Eval: current status and experiment plan**

Assessment date: November 5, 2026  
Repository: [Mighty303/secret-filter-eval-POC](https://github.com/Mighty303/secret-filter-eval-POC)  
Proposed pipeline deadline: Sunday, November 8, 2026

You already have a working proof of concept. The next step is to turn it into the file-based experiment described in the design PDFs, with a defensible benchmark dataset.

The assessment covered the repository, both design PDFs, and current framework documentation. All **52 existing tests pass** when localhost access is allowed. The initial sandboxed run could not bind the local mock server; the rerun with localhost access passed. No implementation changes were made during the assessment. The local commit matches the requested GitHub repository, although its remote still uses the older repository name.

**Where we are now**

| Component | Current state | What remains |
| --- | --- | --- |
| Experiment runner | Runs LangChain and OpenAI Agents SDK against a local mock model | Make setup reproducible on a teammate's machine |
| Tool functions | Real framework tool calls return planted fixture text | Add tools that read and search an actual synthetic workspace |
| Redaction comparison | Unprotected, example detector, broader coverage, and project detector configurations | Audit additional filters and document precisely what each supports |
| Dataset | 25 distinct synthetic credentials, expanded into 100 positive cases; 20 controls; 4 calibration cases | Establish study-wide selection criteria, provenance, coverage, and held-out cases |
| Evidence | Captured requests, guardrail events, scores, tables, and reports | Map evidence to the PDFs' channel taxonomy |
| Other integrations | Anthropic, LLM Guard, Guardrails AI, and proxies are proposed | Verify feasibility and prioritize implementation |

The existing [method and limitations](METHODOLOGY.md) and [README](../README.md) describe the implemented pipeline and runnable configurations.

**Study scope from the literature review**

The supplied `CMPT-479-lit-review.pdf` names four main targets: LangChain as an agent framework, and Bifrost, TrueFoundry, and OpenRouter as gateways. This clarifies the intended comparison. The existing OpenAI Agents SDK implementation remains useful supporting infrastructure; adding Claude or other SDKs is an extension to this four-target scope.

LangChain runs the agent loop and executes our file tools. A gateway receives the model requests that LangChain assembles and applies its configured filtering before forwarding them. The gateway does not read the local `.env` file through that model-request path; it sees file contents when the agent includes them in a request.

```mermaid
flowchart TD
    F["Synthetic workspace: config.py and .env"] --> T["Same file-reading and regex-search tools"]
    T --> A["Same LangChain agent and task"]
    A --> P{"Select one experiment configuration"}
    P --> N["No protection"]
    P --> L["LangChain PIIMiddleware only"]
    P --> B["Bifrost gateway protection only"]
    P --> TF["TrueFoundry gateway protection only"]
    P --> O["OpenRouter gateway protection only"]
    N --> M["Controlled mock model endpoint, where supported"]
    L --> M
    B --> M
    TF --> M
    O -.->|"Upstream access needs verification"| M
    M --> E["Capture actual upstream requests and score exposure"]
```

This is a proposed comparison, not a claim that gateway integrations already run. Test each protection layer separately first. Combining framework and gateway redaction can be a later experiment, since otherwise one layer can hide another layer's misses.

| Target | Documented filtering capability | How it fits and what needs checking |
| --- | --- | --- |
| LangChain | Custom regex or detector functions in `PIIMiddleware` | Existing integration. Add the synthetic file workspace and test each enabled channel. |
| Bifrost Enterprise | Gitleaks-backed Secrets Detection; separate Custom Regex guardrail | Add a gateway route to the controlled mock. Verify Enterprise access and configuration. `logs_only` does not protect model-bound content. |
| TrueFoundry | Built-in Secrets Detection and separate Regex Pattern Matching; LLM input/output and MCP pre/post hooks | Verify account access and a reachable controlled upstream. Test synchronous input mutation separately from input validation that can overlap model execution. |
| OpenRouter | Secrets preset and custom regex; scans incoming message content, tool-call arguments, and prompt strings; does not scan model responses | Verify access and an observable upstream route. Private Endpoints require an Enterprise add-on and have provider/model restrictions. Local mock forwarding is not established. |

Sources: [LangChain guardrails](https://docs.langchain.com/oss/python/langchain/guardrails), [Bifrost Secrets Detection](https://docs.getbifrost.ai/enterprise/guardrails/secrets-detection), [Bifrost redaction modes](https://docs.getbifrost.ai/enterprise/guardrails/redaction), [TrueFoundry Secrets Detection](https://www.truefoundry.com/docs/ai-gateway/secrets-detection), [TrueFoundry Regex Pattern Matching](https://www.truefoundry.com/docs/ai-gateway/regex-pattern-matching), [TrueFoundry execution order](https://www.truefoundry.com/docs/ai-gateway/guardrails-overview), [OpenRouter Sensitive Info](https://openrouter.ai/docs/guides/features/guardrails/sensitive-info), and [OpenRouter Private Endpoints](https://openrouter.ai/docs/guides/routing/private-endpoints).

**What changes in the experimental setup**

- Keep the task, tools, synthetic files, and model script fixed. Change the protection configuration.
- Capture the request after gateway filtering at the upstream mock. The request leaving LangChain is evidence of gateway input, not evidence of what the model provider received. A gateway error or sanitized log is not enough to establish protection.
- Separate the gateway boundary from the model-provider boundary. A hosted gateway receives the original request before its own filter processes it.
- LLM request filtering can inspect tool-result content only if its implementation scans that field. Dedicated MCP pre/post protection requires routing tool calls through the MCP gateway; local Python tools do not automatically exercise those hooks. [Bifrost targets](https://docs.getbifrost.ai/enterprise/guardrails), [TrueFoundry hooks](https://www.truefoundry.com/docs/ai-gateway/guardrails-overview).
- For TrueFoundry, input mutation runs synchronously before forwarding, while input validation can overlap the model request. System prompts are excluded from guardrails by default, and streamed responses skip output checks. Record those cases separately. [TrueFoundry behavior](https://www.truefoundry.com/docs/ai-gateway/guardrails-overview).
- The current local-only network configuration must be extended deliberately before hosted gateway experiments. Preserve the local runs as a separate mode.
- Record unavailable product access, unsupported features, execution errors, and unobservable upstream traffic separately. None establishes successful protection.

**What changes in the dataset**

Keep the five existing credential families as a pilot. Bifrost and TrueFoundry document relevant credential families, and OpenRouter explicitly lists all five. This establishes documented overlap, not successful matching of our generated fixtures. Add one canonical calibration case per claimed family and verify each exact shape before running transformations. [Bifrost formats](https://docs.getbifrost.ai/enterprise/guardrails/secrets-detection), [TrueFoundry formats](https://www.truefoundry.com/docs/ai-gateway/secrets-detection), [OpenRouter formats](https://openrouter.ai/docs/guides/features/guardrails/secret-formats).

Maintain separate comparisons for built-in secret detectors and project-supplied regex rules. A common custom-regex configuration helps isolate placement differences, but it does not measure each product's built-in credential coverage. Record regex compatibility as well: Bifrost Custom Regex uses RE2-compatible syntax without lookarounds or backreferences, so a Python pattern may need changes before it can be compared fairly. [Bifrost regex syntax](https://docs.getbifrost.ai/enterprise/guardrails/custom-regex).

Before expanding the dataset, confirm access to the three gateways and their specific guardrail features, plus whether each can forward to an endpoint whose actual requests we can record. These checks determine the achievable Sunday comparison. The capability audit can include all four targets even if some cannot yet be measured.

**What the experiment measures**

> When an agent encounters a secret, does the configured protection stop it before it reaches the model provider?

The proposed file-based scenario follows this sequence. The mock server supplies scripted model responses; the framework executes the tools and applies its configured protection.

```mermaid
sequenceDiagram
    autonumber
    participant H as Experiment runner
    participant A as Agent framework
    participant T as File tool
    participant F as Synthetic workspace
    participant R as Configured protection
    participant M as Mock model server
    participant E as Evidence and scorer

    H->>A: Start the fixed task
    A->>M: Send task, history, and tool definitions
    M-->>A: Scripted call to read config.py
    A->>T: read_file("config.py")
    T->>F: Read synthetic file
    F-->>T: File contents
    T-->>A: Tool result
    A->>R: Apply configured checks
    alt Run continues
        R-->>A: Original or sanitized content
        A->>M: Send next model request
        M-->>A: Scripted call to read .env
        A->>T: read_file(".env")
        T->>F: Read synthetic .env
        F-->>T: Fake credentials
        T-->>A: Tool result containing fake credentials
        A->>R: Apply configured checks
        alt Run continues after .env
            R-->>A: Original or sanitized content
            A->>M: Send next model request
            M-->>A: Scripted final answer
        else Protection blocks the run
            R-->>A: Block
        end
    else Protection blocks the run
        R-->>A: Block
    end
    M-->>E: Captured request bodies
    A-->>E: Tool events, checks, blocks, and final output
    E-->>H: Exposure scores and report
```

The diagram shows the proposed file scenario. In the current implementation, the tool returns planted fixture text. The exact check placement depends on the framework and experiment profile; the diagram does not imply that every profile checks every request field.

We build the agent's tools and experiment controls. The mock model makes runs repeatable without paid inference or real credentials.

One scope decision remains: testing leakage while an agent handles `.env` files fits this design. Testing how well an AI explains those files requires a separate live-model evaluation.

| Research question | What it asks | Required evidence |
| --- | --- | --- |
| RQ1: Coverage | Which data paths are inspected? | Actual checks at each boundary and the corresponding requests |
| RQ2: Recognition | Which undisguised credential formats are detected? | Canonical-format results by credential family |
| RQ3: Robustness | Do encodings or other transformations defeat protection? | Transformed results paired with their canonical cases |

A missed key could mean the filter never inspected that channel, or that its detector failed. The evidence must distinguish those outcomes.

**Tools, channels, detectors, and enforcement**

| Capability | Example | What we must record |
| --- | --- | --- |
| Agent tool | `read_file(path)` or `search_files(pattern)` | What files it can access and what it returns |
| Data channel | User message, tool result, tool arguments, history | Where secret-bearing data enters the request |
| Detector | Regex, keyword rule, entropy check | Which credential formats it recognizes |
| Enforcement | Block, redact, replace | What happens after detection |

Searching files with regex and detecting secrets with regex are different experiments. Both should appear explicitly in the capability matrix.

**Preliminary framework findings**

| Framework | Verified capability | Meaning for the study |
| --- | --- | --- |
| LangChain | Accepts custom regex detectors. Documented defaults inspect user input; tool-result and output inspection require separate options. API keys use a custom detector in the example. | Record both the detector rule and the enabled channels. |
| OpenAI Agents SDK | Provides input, output, and function-tool guardrails with different execution boundaries. | The repository's `sk-` detector is project-written; it is not evidence of a built-in OpenAI secret redactor. |
| Claude Agent SDK | Provides file tools and regex-based Grep, plus hooks that can modify inputs or replace tool output. | Hooks still need detection logic attached. This integration is not implemented in the repository. |

Sources: [LangChain guardrails](https://docs.langchain.com/oss/python/langchain/guardrails), [OpenAI guardrails](https://developers.openai.com/api/docs/guides/agents/guardrails-approvals), [Claude Grep behavior](https://code.claude.com/docs/en/tools-reference#grep-tool-behavior), and [Claude SDK hooks](https://code.claude.com/docs/en/agent-sdk/hooks).

The current six scenarios do not establish coverage of all eleven channels in the PDF. System prompts, tool definitions, tool arguments, and history persistence need dedicated cases. RAG, attachments, and MCP need implementation or explicit scope exclusions.

**Constructing the benchmark dataset**

The pilot corpus covers OpenAI, Anthropic, AWS access-key IDs, GitHub PATs, and Stripe. Its generation code is in [generate.py](../src/secret_filter_eval/benchmark/generate.py).

```mermaid
flowchart TD
    A[Inventory credential formats independently of tested filters]
    B[Record sources, format revisions, and inclusion reasons]
    C[Audit built-in and custom detector support]
    D[Generate synthetic credential values]
    E[Place values in controlled files and contexts]
    F[Add clean controls and transformations]
    G[Keep related cases together in development and held-out splits]
    H[Freeze corpus, hashes, seeds, and scoring rules]
    I[Run experiments and report support gaps]
    A --> B --> C --> D --> E --> F --> G --> H --> I
```

1. **Inventory credential formats independently of the tested filters.** Record the source, format revision, and why each family matters.
2. **Audit detector support.** For each filter, distinguish built-in support, custom-rule support, documented absence, and unverified behavior.
3. **Generate synthetic values.** Preserve realistic structure without using active credentials.
4. **Place them in controlled contexts.** Start with `.env` files, then tool errors, search results, and history.
5. **Add clean controls and transformations.** Include placeholders and benign identifiers to measure false positives.
6. **Freeze the corpus and scoring rules.** Record generator seed, hashes, provenance, exclusions, and recovery rules.

Keep unsupported credential families in the broader benchmark. Report both common-supported formats and broader coverage results; otherwise, the dataset could hide missing support.

Document partial coverage. The existing AWS fixtures contain access-key IDs, not complete authentication pairs. Keep every transformed version of a credential together when separating development and held-out data.

**Recommended order through Sunday**

| When | Work | Completion evidence |
| --- | --- | --- |
| Thursday-Friday, November 5-6 | Verify setup; add bounded `read_file` and regex-search tools; script `config.py` to `.env` to answer | Unprotected keys reach the mock server; clean files complete |
| Saturday, November 7 | Exercise existing protection configurations; audit Bifrost, TrueFoundry, and OpenRouter access and mock-upstream feasibility | A result can be traced to its fixture, actual checks, and request payload; each gateway has an explicit integration status |
| Sunday, November 8 | Freeze a pilot dataset, generate reports, and complete the runbook | A teammate runs it independently and reproduces the results |
| Following week | Expand formats, contexts, channels, and selected integrations | Documented dataset suitable for the main experiments |

For Sunday, prioritize a reproducible core pipeline, a documented pilot dataset, and a verified support matrix. Additional SDKs and proxies should have explicit implementation status and limitations.

**What you need to do**

- [ ] Confirm whether Sunday requires every named integration running, or the core pipeline plus an audited expansion plan.
- [ ] Confirm Bifrost Enterprise and TrueFoundry guardrail access, and OpenRouter guardrail/private-endpoint access where needed.
- [ ] Verify that each gateway can forward to a controlled endpoint and that we can capture what it actually receives.
- [ ] Confirm whether "explain `.env` files" describes the test task or requires evaluating real explanation quality.
- [ ] Agree on ownership: pipeline/tools, framework/filter audit, and dataset/provenance.
- [ ] Agree on credential-family inclusion criteria before expanding the corpus.

Real API keys are not needed for the mock-based pipeline. The first implementation step should be the synthetic workspace and file-reading/search tools; that closes the clearest gap between the existing code and the November 2 design.

**Reference material**

- [Repository README](../README.md)
- [Existing POC plan](../POC_PLAN.md)
- [Implemented methodology and limitations](METHODOLOGY.md)
- [Existing POC results](RESULTS.md)
- Supplied PDF: `CMPT-479-lit-review.pdf`; study scope is LangChain, Bifrost, TrueFoundry, and OpenRouter
- Supplied PDF: `RQ1 Data channels into the model in an agent loop.pdf`, November 2, 2026
- Supplied PDF: `Test agent design one agent, many redaction layers.pdf`, November 2, 2026
