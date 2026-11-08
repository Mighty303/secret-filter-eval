# Experiments 1–3

The source is [CMPT 479 - Logs](https://docs.google.com/document/d/1dbLxqI-H0S6RH4EuLz1YigPp_v8p6EO2SSmqoZI2kTw/edit?tab=t.0). This replaces the old step-by-step demo roadmap as the active experiment plan. Earlier implementations and results remain in `poc/` and Git history.

| Status | Work |
| --- | --- |
| Implemented | Experiment 1: user-supplied synthetic key → tool arguments → `.env` modification. |
| Implemented | Experiment 2: `.env` read → tool output → model request and possible final disclosure. |
| Implemented | Experiment 3: real Python authentication exception → captured stderr/tool output → model context and execution logs. |
| Implemented | Fresh workspace per run, bounded tools, clean child environment, macOS subprocess network denial. |
| Implemented | Shared runner using existing Claude and OpenAI adapters; provider code remains separate. |
| Implemented | Four protection profiles and clean controls, with independent action/exposure scoring. |
| Implemented | Experiment-driven web UI, editable prompts, synthetic fixture, limits, and saved evidence. |
| Implemented | Backend session-key cache, optional macOS Keychain adapter, Replace and Forget controls. |
| Verified offline | Workflow comparisons through both native request formats, credential lifecycle, and browser API restrictions. |
| Pending | User selection of persistent versus session caching; no real credential has been saved by this implementation task. |
| Pending | Live smoke run with a user-supplied key and accessible model ID; no paid calls made during verification. |
| Pending | Native Keychain save/retrieve exercise; automated lifecycle tests use an isolated stand-in. |
| Future | Import the team's credential dataset and freeze the evaluation corpus. |
| Future | Broader detector/framework comparisons, disguise recovery, repetitions, and aggregate research reporting. |

Implementation details and commands are in [README.md](../README.md). Protocols, matching rules, and validation scope are in [TESTS.md](TESTS.md).
