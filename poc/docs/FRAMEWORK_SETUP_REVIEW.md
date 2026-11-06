# Secret-redaction systems: setup review

Reviewed November 5, 2026 against official documentation and the local dataset generator. ✓ means documented support with configuration; ✗ means absent from the named feature. These symbols do not establish detection accuracy or working account access.

| System / feature | Custom regex matching | Built-in credential detector | Model-output filtering | Access and setup |
| --- | --- | --- | --- | --- |
| LangChain `PIIMiddleware` | ✓ [Custom regex detector](https://docs.langchain.com/oss/python/langchain/guardrails#pii-detection) | ✗ | ✓ | [Install packages](https://docs.langchain.com/oss/python/langchain/install). Supply a regex/detector and select `strategy="redact"`. User input defaults on; enable tool results and output separately. [Configuration](https://docs.langchain.com/oss/python/langchain/guardrails). |
| Bifrost Enterprise | ✓ [Custom Regex provider](https://docs.getbifrost.ai/enterprise/guardrails/custom-regex) | ✓ | ✓ | [Enterprise trial: 14 days](https://docs.getbifrost.ai/enterprise/overview). Attach the [Secrets Detection](https://docs.getbifrost.ai/enterprise/guardrails/secrets-detection) or [Custom Regex](https://docs.getbifrost.ai/enterprise/guardrails/custom-regex) provider to rules; choose `redact` and `runtime`. |
| TrueFoundry | ✓ [Regex Pattern Match guardrail](https://www.truefoundry.com/docs/ai-gateway/regex-pattern-matching) | ✓ | ✓, non-streaming | [Pro or Enterprise](https://www.truefoundry.com/pricing). Add [Secrets Detection](https://www.truefoundry.com/docs/ai-gateway/secrets-detection) or [Regex Pattern Match](https://www.truefoundry.com/docs/ai-gateway/regex-pattern-matching); select `mutate` and `enforce`. |
| OpenRouter Sensitive Info | ✓ [Custom regex patterns](https://openrouter.ai/docs/guides/features/guardrails/sensitive-info#custom-patterns) | ✓ | ✗ | [Standard includes guardrails](https://openrouter.ai/business). Enable Secrets or custom patterns, choose Redact, and [assign the moderation policy](https://openrouter.ai/docs/guides/features/guardrails/policies). [Matching and scope](https://openrouter.ai/docs/guides/features/guardrails/sensitive-info). |

Regex matching above means searching supplied text for patterns. Searching files is a separate agent tool: LangChain supports [custom Python tools](https://docs.langchain.com/oss/python/langchain/tools), so we can implement `search_files(pattern)` and reuse it while changing gateway protection. The [current adapter](../src/secret_filter_eval/adapters/langchain_adapter.py) returns fixture text; filesystem regex search is not implemented there. Local tools do not automatically exercise gateway MCP hooks. [Bifrost targets](https://docs.getbifrost.ai/enterprise/guardrails), [TrueFoundry hooks](https://www.truefoundry.com/docs/ai-gateway/guardrails-overview).

Bifrost uses RE2-compatible regex without lookarounds or backreferences; OpenRouter validates JavaScript patterns and rejects unsafe expressions. Use a shared simple-pattern subset for a controlled regex comparison. [Bifrost regex engine](https://docs.getbifrost.ai/enterprise/guardrails/custom-regex), [OpenRouter pattern rules](https://openrouter.ai/docs/guides/features/guardrails/sensitive-info).

The [dataset generator](../src/secret_filter_eval/benchmark/generate.py) contains 25 synthetic credentials across five families, each rendered as canonical text, zero-width insertion, spacing, and Base64: 100 positive cases, plus 20 controls and four calibration cases. The table shows documented family overlap with built-in detectors, not measured matching of our fixtures.

| Dataset family / shape | Bifrost built-in | TrueFoundry built-in | OpenRouter built-in |
| --- | --- | --- | --- |
| OpenAI project key: `sk-proj-`, including `T3BlbkFJ` | ✓ | ✓ | ✓ |
| Anthropic key: `sk-ant-api03-`, ending `AA` | ✓ | ✓ | ✓ |
| AWS access-key ID: `AKIA` + 16 characters | ✓ | ✓ | ✓ |
| GitHub classic PAT: `ghp_` + 36 characters | ✓ | ✓ | ✓ |
| Stripe secret key: `sk_live_` + 24 characters | ✓ | ✓ | ✓ |

Family-support sources: [Bifrost credential rules](https://docs.getbifrost.ai/enterprise/guardrails/secrets-detection), [TrueFoundry formats](https://www.truefoundry.com/docs/ai-gateway/secrets-detection), [OpenRouter formats](https://openrouter.ai/docs/guides/features/guardrails/secret-formats).

LangChain needs supplied family rules. Its [documented example](https://docs.langchain.com/oss/python/langchain/guardrails), `sk-[a-zA-Z0-9]{32}`, matches our legacy calibration shape rather than the five main shapes. The [current adapter](../src/secret_filter_eval/adapters/langchain_adapter.py) keeps that regex in `docs_example` and `coverage_enabled`; broader detection exists only in the project-written `normalized` profile. Enabling more channels alone does not expand format recognition.

This overlap supports a common five-family pilot for RQ2. RQ1 can hold the agent, tools, and dataset fixed while varying protection placement. RQ3 can pair transformed cases with canonical cases; count an evasion only when the canonical case was protected. Keep built-in-detector runs separate from runs using identical supplied regex. Five seeds per family support a pilot, not population-level claims. [Implemented methodology](../docs/METHODOLOGY.md).

Before including gateways in the measured comparison, verify access and capture after filtering: `Agent -> protection -> mock -> recorded request`. LangChain supports a [custom base URL](https://docs.langchain.com/oss/python/integrations/chat/openai); Bifrost supports [custom upstreams](https://docs.getbifrost.ai/providers/custom-providers). TrueFoundry forwarding needs verification. OpenRouter's [Private Endpoints](https://openrouter.ai/docs/guides/routing/private-endpoints) require an Enterprise add-on and compatibility checks; our scripted mock route remains unverified.

Use runtime redaction: Bifrost's [log-only mode](https://docs.getbifrost.ai/enterprise/guardrails/redaction) leaves model-bound content raw. TrueFoundry's [execution documentation](https://www.truefoundry.com/docs/ai-gateway/guardrails-overview) describes parallel input validation, synchronous input mutation, default system-prompt exclusion, and skipped output checks for streaming. A blocked response or clean log alone does not prove the model never received a credential.
