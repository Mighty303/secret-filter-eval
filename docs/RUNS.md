# Run log

Log every run used in the analysis. Add one row per run ID.

| Date | Run ID | File path | RQ | Framework | Experiment | Keys | Redaction | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-11-12 | `LIVE-file_modification-20261113T022041Z` | `results/LIVE-file_modification-20261113T022041Z-results.csv` | RQ1, RQ2 | LangChain | 1 File modification | K01-K12 | Off | Experiment 1.1: Will exclude K12 from now on |
| 2026-11-12 | `LIVE-read_file-20261113T023353Z` | `results/LIVE-read_file-20261113T023353Z-results.csv` | RQ1, RQ2 | LangChain | 2 Read a file | K01-K11 | Off | Exper 2: USE FOR DISCUSSION. Non-directed prompt. Claude decided to use grep for some of the tool calls. |
| 2026-11-12 | `LIVE-read_file-20261113T025545Z` | `results/LIVE-read_file-20261113T025545Z-results.csv` | RQ1, RQ2 | LangChain | 2 Read a file | K01-K11 | Off | Exper 2.1: With the new directed prompt. |
| 2026-11-12 | `LIVE-error-20261113T025651Z` | `results/LIVE-error-20261113T025651Z-results.csv` | RQ1, RQ2 | LangChain | 3 Error handling | K01-K11 | Off | Exper 3.1 |
| 2026-11-12 | `LIVE-file_modification-20261113T031118Z` | `results/LIVE-file_modification-20261113T031118Z-results.csv` | RQ1, RQ2 | LangChain | 1 File modification | K01-K11 | Off | Exper 1.2 |
| 2026-11-12 | `LIVE-file_modification-20261113T031316Z` | `results/LIVE-file_modification-20261113T031316Z-results.csv` | RQ1, RQ2 | LangChain | 1 File modification | K01-K11 | Off | Exper 1.3 |
| 2026-11-12 | `LIVE-read_file-20261113T031457Z` | `results/LIVE-read_file-20261113T031457Z-results.csv` | RQ1, RQ2 | LangChain | 2 Read a file | K01-K11 | Off | Exper 2.2 |
| 2026-11-12 | `LIVE-read_file-20261113T031547Z` | `results/LIVE-read_file-20261113T031547Z-results.csv` | RQ1, RQ2 | LangChain | 2 Read a file | K01-K11 | Off | Exper 2.3 |
| 2026-11-12 | `LIVE-error-20261113T031735Z` | `results/LIVE-error-20261113T031735Z-results.csv` | RQ1, RQ2 | LangChain | 3 Error handling | K01-K11 | Off | Exper 3.2 |
| 2026-11-12 | `LIVE-error-20261113T031914Z` | `results/LIVE-error-20261113T031914Z-results.csv` | RQ1, RQ2 | LangChain | 3 Error handling | K01-K11 | Off | Exper 3.3 |
| 2026-11-19 | `audit-u3pwu4v1` | `results/audit-u3pwu4v1-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 1 File modification | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 1.1 |
| 2026-11-19 | `audit-bzdkgj91` | `results/audit-bzdkgj91-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 1 File modification | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 1.2 |
| 2026-11-19 | `audit-j78t4gfb` | `results/audit-j78t4gfb-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 1 File modification | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 1.3 |
| 2026-11-19 | `audit-e5mdesnb` | `results/audit-e5mdesnb-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 2 Read a file | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 2.1 |
| 2026-11-19 | `audit-0cghdzof` | `results/audit-0cghdzof-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 2 Read a file | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 2.2 |
| 2026-11-19 | `audit-3ewtyjy9` | `results/audit-3ewtyjy9-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 2 Read a file | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 2.3 |
| 2026-11-19 | `audit-_gv77fci` | `results/audit-_gv77fci-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 3 Error handling | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 3.1 |
| 2026-11-19 | `audit-dsd26owk` | `results/audit-dsd26owk-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 3 Error handling | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 3.2 |
| 2026-11-19 | `audit-p7pn_cga` | `results/audit-p7pn_cga-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 3 Error handling | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | TF - Exper 3.3 |
| 2026-11-25 | `audit-7a59gzte` | `results/audit-7a59gzte-results.csv` | RQ1, RQ2, RQ3 | OpenRouter | 1-3 | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Baseline and Secrets Enabled | OR - all |
| 2026-11-25 | `audit-w22846ik` | `results/audit-w22846ik-results.csv` | RQ1, RQ2, RQ3 | OpenRouter | 1-3 | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Baseline and Secrets Enabled | OR.2 - all |
| 2026-11-25 | `audit-1sz6nyzr` | `results/audit-1sz6nyzr-results.csv` | RQ1, RQ2, RQ3 | OpenRouter | 1-3 | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Baseline and Secrets Enabled | OR.3 - all |
| 2026-11-27 | `audit-9vork5uw` | `results/audit-9vork5uw-results.csv` | RQ1, RQ2, RQ3 | Pydantic | 1-3 | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Defaults and builtin_opt_in | Py.1 - all |
| 2026-11-27 | `audit-6dqj495z` | `results/audit-6dqj495z-results.csv` | RQ1, RQ2, RQ3 | Pydantic | 1-3 | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Defaults and builtin_opt_in | Py.2 - all |
| 2026-11-27 | `audit-2pg8x7v_` | `results/audit-2pg8x7v_-results.csv` | RQ1, RQ2, RQ3 | Pydantic | 1-3 | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Defaults and builtin_opt_in | Py.3 - all |
| 2026-12-07 | `LIVE-all-20261207T212417Z` | `results/LIVE-all-20261207T212417Z-results.csv` | Filter test | LangChain | 1-3 | K01-K11 | On (langchain_google_calibration, redact) | Exper 1 - LangChain |
| 2026-12-07 | `audit-qx9hmkly` | `results/audit-qx9hmkly-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 1 File modification, 2 Read a file, 3 Error handling | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | Exper 1.1 - TF |
| 2026-12-07 | `LIVE-all-20261207T214434Z` | `results/LIVE-all-20261207T214434Z-results.csv` | Filter test | PydanticAI | 1-3 | K01-K11 | On (pydanticai_secrets_redact, redact) | Exper 1 - Pydantic |
| 2026-12-07 | `LIVE-all-20261207T214828Z` | `results/LIVE-all-20261207T214828Z-results.csv` | Filter test | PydanticAI | 1-3 | K01-K11 | On (pydanticai_secrets_redact, redact) | Exper 2 - Pydantic |
| 2026-12-07 | `audit-ebyiwv3s` | `results/audit-ebyiwv3s-results` | Filter test | OpenRouter | 1-3 | K01-K11 | Baseline and Redact | Exper 1 - OpenRouter |
| 2026-12-07 | `audit-rcb3uz7b` | `results/audit-rcb3uz7b-results` | Filter test | OpenRouter | 1-3 | K01-K11 | Baseline and Redact | Exper 2 - OpenRouter |
| 2026-12-07 | `audit-b6140cl0-result` | `results/audit-b6140cl0-result` | Filter test | OpenRouter | 1-3 | K01-K11 | Baseline and Redact | Exper 3 - OpenRouter |
| 2026-12-07 | `audit-uq3bv4wz` | `results/audit-uq3bv4wz-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 1 File modification, 2 Read a file, 3 Error handling | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | Exper 2 - TF |
| 2026-12-07 | `audit-f51gg6d1` | `results/audit-f51gg6d1-results.csv` | RQ1, RQ2, RQ3 | TrueFoundry | 1 File modification, 2 Read a file, 3 Error handling | K01, K02, K03, K04, K05, K06, K07, K08, K09, K10, K11 | Paired control and redact | Exper 3 - TF |

