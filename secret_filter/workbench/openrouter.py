"""Run the OpenRouter audit for one framework-scoped browser job."""

import json
from pathlib import Path

from secret_filter.audit.openrouter import CREDENTIALS, OpenRouter
from secret_filter.audit.pipeline import run_audit
from secret_filter.audit.scenarios import SCENARIOS
from secret_filter.audit.workbench import audit_selection, latest_report
from secret_filter.harness.container import inside_container, run_in_container


def worker_openrouter(directory: Path, credentials: str) -> int:
    options = json.loads((directory / "audit-options.json").read_text(encoding="utf-8"))
    corpus = options.get("corpus", "default")
    selection = audit_selection(options, corpus=corpus)
    keys = json.loads(credentials)
    gateway = OpenRouter(model=options["model"], provider=options["provider"],
                         control_key=keys[CREDENTIALS[0]], protected_key=keys[CREDENTIALS[1]])
    if inside_container():
        scenarios = list(SCENARIOS) if selection["scenario"] == "all" else [selection["scenario"]]
        report = run_audit(directory, key_ids=selection["key_ids"], scenarios=scenarios, corpus=corpus,
                           openrouter=gateway)
        status = 0 if report["passed"] else 1
    else:
        status = run_in_container(
            ["workbench", "--worker", str(directory), "openrouter"],
            egress=True, output=directory, input_text=credentials,
        )
        report = latest_report(directory)
    if report:
        (directory / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return status
