# Recorded local demonstration

[Watch/download the MP4](demo.mp4) or view the [animated GIF](demo.gif).

The clip captures four actual commands:

1. Print installed framework versions and experiment scope.
2. Run the smoke configuration: 240 episodes across both real agent frameworks,
   four configurations, and six scenarios, using the local mock model server.
3. Check six selected calibration observations against the recorded HTTP request bodies.
4. Run the project's automated tests.

The request evidence demonstrates a blocked input, a tool-result leak when tool inspection is
disabled, a blocked tool result when inspection is enabled, safe tool-output replacement,
an encoded leak, and prevention by the project normalization heuristic. Calibration examples
are excluded from the main research rates. The SDK detector shown is the project's
proposal-based adaptation, as described in the main README.

## Capture provenance

- [demo.cast](demo.cast): timestamped asciicast v2 terminal transcript.
- [capture.json](capture.json): exact commands, exit codes, chapter times, capture method,
  source commit, and whether the working tree had changes.
- [evidence.json](evidence.json): independently checked observations, framework versions,
  source hashes, and hashes of the underlying run's evidence files. No credential values.

The video is a terminal replay rendered from actual subprocess stdout/stderr, with command echo
and reading pauses added. It is not a screen capture of the desktop. No command results are
fabricated or replaced. The server uses scripted model replies; there is no real LLM inference.
The raw local run directory is recorded in `evidence.json` and is ignored by Git.

Hashes let someone with those local artifacts check they match this capture; they are not
independent attestation of the program. To inspect the behavior yourself, repeat the run below.

## Repeat the demonstration

From the repository root, after installing the locked project dependencies:

```bash
.venv/bin/secret-filter-eval run --config configs/smoke.toml --output artifacts/my-demo
.venv/bin/python scripts/demo_evidence.py check --run artifacts/my-demo
.venv/bin/python -m pytest -q --color=no
```

To create a new recording, install `ffmpeg` and use a new output directory:

```bash
.venv/bin/python scripts/record_demo.py --output artifacts/new-recording
```

The recorder uses Pillow, already installed through Matplotlib. It looks for a system monospace
font and falls back to Pillow's bundled font. It requires no desktop recording permission,
provider credentials, or cloud video service. Encoding happens locally.
