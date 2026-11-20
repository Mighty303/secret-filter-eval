"""Browser launch of the paired TrueFoundry audit; authentication travels over stdin."""

from dataclasses import dataclass
import json
import os
import signal
from pathlib import Path

from secret_filter.audit.configuration import load_keys
from secret_filter.audit.pipeline import run_audit
from secret_filter.audit.scenarios import SCENARIOS, inputs
from secret_filter.audit.truefoundry import Gateway
from secret_filter.audit.workbench import audit_selection
from secret_filter.harness.container import inside_container, run_in_container
from secret_filter.records import Record


def settings() -> dict:
    from secret_filter.workbench.isolation import automatic
    return {
        "automatic_connection": automatic(),
        "base_url": os.environ.get("TRUEFOUNDRY_BASE_URL", ""),
        "control_model": os.environ.get("TRUEFOUNDRY_CONTROL_MODEL", "audit-control/scripted-model"),
        "redact_model": os.environ.get("TRUEFOUNDRY_REDACT_MODEL", "audit-redact/scripted-model"),
        "mock_port": int(os.environ.get("TRUEFOUNDRY_MOCK_PORT", "18099")),
        "credential_configured": bool(os.environ.get("TRUEFOUNDRY_API_KEY", "").strip()),
    }


@dataclass(kw_only=True)
class GatewayOptions(Record):
    base_url: str
    control_model: str
    redact_model: str
    mock_port: int
    key_ids: list[str]
    scenario: str

    @classmethod
    def parse(cls, payload: dict, credential: str):
        defaults = settings()
        values = {name: payload.get(name, defaults[name])
                  for name in ("base_url", "control_model", "redact_model", "mock_port")}
        if any(not isinstance(values[name], str) or len(values[name]) > 500
               for name in ("base_url", "control_model", "redact_model")):
            raise ValueError("Enter a gateway URL and two model routes of at most 500 characters.")
        if type(values["mock_port"]) is not int:
            raise ValueError("Mock port must be an integer.")
        if os.environ.get("SECRET_FILTER_GATEWAY_CONTAINER"):
            for name in ("base_url", "control_model", "redact_model", "mock_port"):
                if values[name] != defaults[name]:
                    raise ValueError("These gateway settings differ from the managed connection. Use the launcher's settings or restart it with the desired routes and port.")
        Gateway(**values, api_key=credential)  # Validate transport and prevent auth in saved settings.
        selection = audit_selection(payload, default_keys=["K05"], default_scenario="read_file")
        keys, scenario = selection["key_ids"], selection["scenario"]
        for key in load_keys():
            scenarios = SCENARIOS if scenario == "all" else [scenario]
            if key.id in keys and (credential in key.value or any(
                    credential in inputs(task, key)[0] for task in scenarios)):
                raise ValueError("Keep the gateway API key out of the test fixtures.")
        return cls(**values, key_ids=keys, scenario=scenario)

    def gateway(self, credential: str) -> Gateway:
        return Gateway(base_url=self.base_url, control_model=self.control_model,
                       redact_model=self.redact_model, mock_port=self.mock_port, api_key=credential)


def worker_gateway(directory: Path, payload: dict) -> int:
    credential = payload["credential"]
    options = GatewayOptions.parse(payload["options"], credential)
    if not inside_container() and payload.get('automatic_connection'):
        from secret_filter.workbench.isolation import connected
        def stop(signum, frame):
            raise KeyboardInterrupt
        previous = signal.signal(signal.SIGTERM, stop)
        try:
            (directory / 'connection-stage.json').write_text(json.dumps({'stage': 'preparing'}))
            with connected(options, credential) as (assigned, container):
                (directory / 'connection-stage.json').write_text(json.dumps({'stage': 'running'}))
                try:
                    return run_in_container(
                        ["workbench", "--worker", str(directory), "truefoundry"], egress=True,
                        output=directory, environment={}, mock_port=assigned.mock_port, gateway_container=container,
                        input_text=json.dumps({"options": assigned.to_dict(), "credential": credential}))
                finally:
                    (directory / 'connection-stage.json').write_text(json.dumps({'stage': 'cleaning'}))
        except (RuntimeError, OSError, ValueError, KeyError) as error:
            (directory / 'connection-error.json').write_text(json.dumps({'error': str(error).replace(credential, '[AUTH_CREDENTIAL_REMOVED]')}))
            return 1
        finally:
            signal.signal(signal.SIGTERM, previous)
    if not inside_container():
        return run_in_container(
            ["workbench", "--worker", str(directory), "truefoundry"], egress=True,
            output=directory, environment={}, mock_port=options.mock_port,
            input_text=json.dumps({"options": options.to_dict(), "credential": credential}),
        )
    report = run_audit(directory, key_ids=options.key_ids,
                       scenarios=list(SCENARIOS) if options.scenario == "all" else [options.scenario],
                       gateway=options.gateway(credential))
    (directory / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["passed"] else 1
