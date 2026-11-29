"""Serve the workbench page and drive worker jobs over a loopback-only HTTP API."""

from datetime import date, datetime, timezone
import json
import os
from html import escape
import signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp
from threading import Lock
import time
from typing import cast
from urllib.parse import parse_qs, urlsplit

from secret_filter import ROOT
from secret_filter.audit.configuration import load_keys
from secret_filter.audit.corpora import CORPORA, GOOGLE_AIZA_CORPUS, fixture_json
from secret_filter.audit.workbench import audit_selection, result_csv
from secret_filter.audit.truefoundry import explain_failure
from secret_filter.fixtures import FIXTURE_FILE_ENV, fixture_env, fixture_id, parse_fixture_env
from secret_filter.records import (ActiveRun, BaselineReport, BaselineResult, Catalog, RunHistory,
                                   RunJob, SuiteState, TestResult, json_value)
from secret_filter.workbench.catalog import catalog, test_map
from secret_filter.workbench.gateway import GatewayOptions, settings as gateway_settings
from secret_filter.workbench.connection import check_connection
from secret_filter.workbench.frameworks import FRAMEWORK_REGISTRY, Framework
from secret_filter.workbench.storage import import_legacy_results
from secret_filter.workbench.run_log import append_archive_log, run_logged
from secret_filter.workbench.publish import PublicationError, publish_saved_run
from secret_filter.workbench.live import (EXPERIMENTS, LIVE_EXCLUDED_KEYS, LiveOptions, LiveReport, LiveState, PROVIDERS,
                                         append_run_log, csv_path, is_logged, latest_live_report,
                                         load_report, presets, read_records, save_report,
                                         validate_credential, write_csv, write_json, write_status)
from secret_filter.records import RequestRecord, ResponseRecord


def gateway_error_text(diagnostic: dict) -> str | None:
    if not diagnostic:
        return None
    return " ".join(explain_failure(diagnostic.get("message", ""), diagnostic.get("http_status"))).strip()


class FrameworkSession:
    """One framework's workers, history, reports, and output directory."""
    @staticmethod
    def stop_live_process(process, timeout=2):
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()

    def __init__(self, output: Path, integration: Framework):
        self.integration = integration
        self.fixture_path = output / "fixtures.env"
        text = self.fixture_path.read_text(encoding="utf-8") if self.fixture_path.exists() else fixture_env()
        self.fixture_text = fixture_env(parse_fixture_env(text))
        self.output = output
        self.repo = ROOT  # results/ and docs/RUNS.md live here
        output.mkdir(parents=True, exist_ok=True)
        self.fixture_path.write_text(self.fixture_text, encoding="utf-8")
        self.cases = catalog()
        self.lock = Lock()
        self.active: RunJob | None = None
        self.results: dict[str, TestResult] = {}
        self.baseline: BaselineReport | None = None
        self.history: list[RunHistory] = []
        self.console = ""
        from secret_filter.audit.workbench import latest_report
        self.audit_report = latest_report(output)
        self.gateway_report = latest_report(output, pointer_name="truefoundry-result.json")
        diagnostic = (self.gateway_report or {}).get("gateway_error") or {}
        self.gateway_error = gateway_error_text(diagnostic)
        self.live_report = latest_live_report(output)
        self.live_directory = Path(self.live_report.directory) if self.live_report else None
        self.live_options = self.live_report.options if self.live_report else None

    def refresh(self):
        if self.active is None:
            return
        job = self.active
        process = job.process
        if process.poll() is None:
            keys = len(self.live_options.key_ids) if job.kind == "live" and self.live_options else 1
            limit = (1500 * keys if job.kind == "live" else
                     900 * len(job.fixture_id.split(",")) if job.kind in ("truefoundry", "openrouter") else
                     900 if job.kind == "audit" else 120)
            if time.monotonic() - job.clock < limit:
                return
            if job.kind in ("live", "truefoundry", "openrouter"):
                self.stop_live_process(process, timeout=15 if job.kind == "truefoundry" else 2)
            else:
                process.kill()
            process.wait()
        job.stream.close()
        self.console = (job.directory / "output.txt").read_text()
        result_path = job.directory / "result.json"
        try:
            report = json.loads(result_path.read_text()) if result_path.exists() else {}
        except ValueError:
            report = {}
        if job.kind == "tests":
            results = {name: TestResult.from_dict(data)
                       for name, data in (report.get("results") or {}).items()}
            for name in job.tests:
                results.setdefault(name, TestResult(status="runner_error", output=self.console))
            for result in results.values():
                result.finished_at = datetime.now(timezone.utc).isoformat()
                result.fixture_id = job.fixture_id
                result.fixture_file = str(job.directory / "fixtures.env")
            self.results.update(results)
        elif job.kind in ("audit", "truefoundry", "openrouter"):
            self.audit_report = report if report.get("manifest") else None
            if job.kind == "truefoundry":
                self.gateway_report = self.audit_report
                diagnostic = report.get("gateway_error") or {}
                self.gateway_error = gateway_error_text(diagnostic) or (
                    None if self.gateway_report else "The TrueFoundry comparison stopped before saving results. Check the gateway URL, routes, and connection, then retry.")
                connection_error = job.directory / 'connection-error.json'
                if connection_error.exists():
                    self.gateway_error = json.loads(connection_error.read_text())['error']
                if self.gateway_report:
                    (self.output / "truefoundry-result.json").write_text(json.dumps(
                        {"directory": report["directory"]}) + "\n")
            if self.audit_report:
                (self.output / "audit-result.json").write_text(json.dumps(
                    {"directory": report["directory"], "passed": report["passed"]}) + "\n")
        elif job.kind == "live":
            self.live_report = load_report(job.directory)
            if self.live_report is None and self.live_options:
                self.live_report = LiveReport(options=self.live_options, directory=str(job.directory),
                                              error="The live run stopped before saving a result.")
                save_report(self.live_report)
            if self.live_report:
                try:
                    write_csv(self.live_report)
                except (OSError, ValueError, KeyError, TypeError):
                    pass  # The JSON evidence remains; the download reports a missing CSV.
                (self.output / "live-result.json").write_text(json.dumps({"directory": str(job.directory)}) + "\n")
        else:
            self.baseline = BaselineReport.from_dict(report) if report else BaselineReport(
                summary=BaselineResult.unavailable(self.console or "Runner failed."),
                requests=[], responses=[])
        self.history.insert(0, RunHistory(id=job.directory.name, kind=job.kind,
                                         status="passed" if process.returncode == 0 else "failed",
                                         directory=str(job.directory), started_at=job.started_at,
                                         fixture_id=job.fixture_id))
        self.history = self.history[:10]
        self.active = None

    def start(self, kind: str, names: list[str] | None = None, *, corpus: str = "default",
              selection: dict | None = None):
        self.integration.validate({**(selection or {}), "kind": kind})
        if kind not in ("tests", "baseline", "audit", "openrouter"):
            raise ValueError("Choose a supported audit, baseline, or engineering check.")
        calibration = kind == "openrouter" and corpus == GOOGLE_AIZA_CORPUS
        if kind in ("audit", "openrouter") and corpus != "default" and not calibration:
            raise ValueError("This integration does not offer the selected key corpus.")
        options = audit_selection(selection or {}, corpus=corpus) if kind in ("audit", "openrouter") else None
        credentials = None
        if options is not None:
            options["framework"] = self.integration.id
            if calibration:
                options["corpus"] = corpus
        if kind == "openrouter":
            from secret_filter.audit.openrouter import CREDENTIALS, OpenRouter

            payload = selection or {}
            values = {name: payload.get(name) for name in ("model", "provider", "control_key", "protected_key")}
            if any(not isinstance(value, str) for value in values.values()):
                raise ValueError("Enter the model, provider, control key, and protected key.")
            config = OpenRouter(**{name: value.strip() for name, value in values.items()})
            options.update(model=config.model, provider=config.provider)
            credentials = json.dumps(dict(zip(CREDENTIALS, config.credentials)))
        allowed = {case.id for case in self.cases}
        selected = sorted(allowed) if names is None else names
        if kind == "tests" and (not isinstance(selected, list) or not selected
                                or any(not isinstance(name, str) or name not in allowed for name in selected)):
            raise ValueError("Select discovered test IDs only.")
        with self.lock:
            self.refresh()
            if self.active is not None:
                raise RuntimeError("A run is already in progress.")
            self.output.mkdir(parents=True, exist_ok=True)
            directory = Path(mkdtemp(prefix="suite-", dir=self.output))
            if options is not None:
                (directory / "audit-options.json").write_text(json.dumps(options) + "\n")
            fixture_path = directory / "fixtures.env"
            fixture_path.write_text(self.fixture_text, encoding="utf-8")
            command = [sys.executable, "-u", "-m", "secret_filter.cli", "workbench", "--worker", str(directory), kind]
            if kind == "tests":
                command.extend(selected)
            stream = (directory / "output.txt").open("w")
            process = None
            try:
                process = subprocess.Popen(
                    command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
                    stdin=subprocess.PIPE if credentials is not None else None,
                    text=credentials is not None, start_new_session=credentials is not None,
                    env={**os.environ, FIXTURE_FILE_ENV: str(fixture_path.resolve())},
                )
                if credentials is not None:
                    assert process.stdin is not None
                    process.stdin.write(credentials)
                    process.stdin.close()
            except OSError:
                if process is not None:
                    self.stop_live_process(process, timeout=2)
                stream.close()
                raise
            self.active = RunJob(directory=directory, kind=kind, tests=selected if kind == "tests" else [],
                                 process=process, stream=stream, clock=time.monotonic(),
                                 started_at=datetime.now(timezone.utc).isoformat(),
                                 fixture_id=fixture_id(self.fixture_text))

    def start_live(self, payload: dict):
        payload = self.integration.validate({**payload, "kind": "live"})
        options = LiveOptions.parse(payload)
        credential = validate_credential(
            options, payload.get("api_key") or os.environ.get(PROVIDERS[options.provider], ""))
        with self.lock:
            self.refresh()
            if self.active is not None:
                raise RuntimeError("A run is already in progress.")
            base, suffix = options.run_id, 1
            while (self.output / options.run_id).exists():
                suffix += 1
                options.run_id = f"{base}-{suffix}"
            directory = self.output / options.run_id
            directory.mkdir(parents=True)
            (directory / "options.json").write_text(json.dumps(options.to_dict(), indent=2) + "\n")
            write_status(directory, "preparing", total=len(options.key_ids))
            command = [sys.executable, "-u", "-m", "secret_filter.cli", "workbench", "--worker", str(directory), "live"]
            environment = {name: value for name, value in os.environ.items()
                           if name not in (*PROVIDERS.values(), "TRUEFOUNDRY_API_KEY", FIXTURE_FILE_ENV)}
            stream = (directory / "output.txt").open("w")
            process = None
            try:
                process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE,
                                           stdout=stream, stderr=subprocess.STDOUT, text=True,
                                           env=environment, start_new_session=True)
                assert process.stdin is not None
                process.stdin.write(json.dumps({"options": options.to_dict(), "credential": credential}))
                process.stdin.close()
            except OSError:
                if process is not None:
                    self.stop_live_process(process)
                stream.close()
                raise
            self.live_options = options
            self.live_directory = directory
            self.live_report = None
            self.active = RunJob(directory=directory, kind="live", tests=[], process=process,
                                 stream=stream, clock=time.monotonic(),
                                 started_at=datetime.now(timezone.utc).isoformat(),
                                 fixture_id=",".join(options.key_ids))

    def start_gateway(self, payload: dict):
        self.integration.validate({**payload, "kind": "truefoundry"})
        credential = payload.get("api_key") or os.environ.get("TRUEFOUNDRY_API_KEY", "")
        if not isinstance(credential, str):
            raise ValueError("Enter a TrueFoundry API key.")
        credential = credential.strip()
        options = GatewayOptions.parse(payload, credential)
        with self.lock:
            self.refresh()
            if self.active is not None:
                raise RuntimeError("A run is already in progress.")
            from secret_filter.workbench.isolation import automatic, assigned
            auto = automatic()
            if auto:
                options = assigned(options)
            else:
                check_connection(options)
            directory = Path(mkdtemp(prefix="truefoundry-", dir=self.output))
            stream = (directory / "output.txt").open("w")
            environment = {name: value for name, value in os.environ.items()
                           if name not in (*PROVIDERS.values(), "TRUEFOUNDRY_API_KEY", FIXTURE_FILE_ENV)}
            process = None
            try:
                process = subprocess.Popen(
                    [sys.executable, "-u", "-m", "secret_filter.cli", "workbench", "--worker",
                     str(directory), "truefoundry"], cwd=ROOT, stdin=subprocess.PIPE,
                    stdout=stream, stderr=subprocess.STDOUT, text=True,
                    env=environment, start_new_session=True)
                assert process.stdin is not None
                process.stdin.write(json.dumps({"options": options.to_dict(), "credential": credential, "automatic_connection": auto}))
                process.stdin.close()
            except OSError:
                if process is not None:
                    self.stop_live_process(process, timeout=15)
                stream.close()
                raise
            self.active = RunJob(directory=directory, kind="truefoundry", tests=[], process=process,
                                 stream=stream, clock=time.monotonic(),
                                 started_at=datetime.now(timezone.utc).isoformat(),
                                 fixture_id=",".join(options.key_ids))
            self.gateway_report = None
            self.gateway_error = None

    def gateway_stage(self):
        if not self.active or self.active.kind != 'truefoundry':
            return None
        try:
            return json.loads((self.active.directory / 'connection-stage.json').read_text())['stage']
        except (OSError, ValueError, KeyError):
            return 'preparing'

    def live_state(self) -> LiveState:
        with self.lock:
            self.refresh()
            active = self.active is not None and self.active.kind == "live"
            status = {"stage": "idle"}
            requests, responses = [], []
            result = self.live_report
            if self.live_directory:
                try:
                    status = json.loads((self.live_directory / "live-status.json").read_text())
                except (OSError, ValueError):
                    status = {"stage": "running" if active else "complete"}
                if active and status.get("key_id"):
                    evidence = next((path for path in sorted((self.live_directory / status["key_id"]).glob("live-*"))
                                     if path.is_dir()), None)
                    if evidence:
                        requests = read_records(evidence / "requests.jsonl", RequestRecord)
                        responses = read_records(evidence / "responses.jsonl", ResponseRecord)
                if active and self.live_options:
                    # Finished keys are saved after each one; show them while the rest run.
                    result = load_report(self.live_directory) or LiveReport(
                        options=self.live_options, directory=str(self.live_directory))
            options = result.options if result else None
            return LiveState(
                active=active,
                providers={name: bool(os.environ.get(variable, "").strip()) for name, variable in PROVIDERS.items()}
                          if self.integration.mode == "live" else {},
                frameworks={self.integration.id: self.integration.label},
                gateway=gateway_settings() if self.integration.mode == "gateway" else {},
                experiments=EXPERIMENTS,
                excluded_keys=LIVE_EXCLUDED_KEYS if self.integration.mode == "live" else {},
                presets=[item.to_dict() for item in presets(self.integration.id).values()],
                stage=status.get("stage", "idle"), current_key=status.get("key_id"),
                completed=status.get("completed", 0),
                total=status.get("total", len(options.key_ids) if options else 0),
                requests=len(requests), responses=len(responses),
                last_status=responses[-1].status if responses else None,
                csv_available=bool(result and not active and csv_path(result).is_file()),
                logged=bool(options and self.publication(options.run_id)), result=result,
                publication=self.publication(options.run_id) if options else None)

    def publication(self, run_id: str) -> dict | None:
        try:
            data = json.loads((self.output / "publications" / f"{run_id}.json").read_text())
            return data if data.get("published") else None
        except (OSError, ValueError):
            return None

    def publish_run(self, run_id: str, target: Path) -> dict:
        publication = publish_saved_run(self.repo, run_id)
        with self.lock:
            directory = self.output / "publications"
            directory.mkdir(exist_ok=True)
            write_json(directory / f"{run_id}.json", publication)
        return {"path": str(target.relative_to(self.repo)), **publication}

    def log_live(self, payload: dict) -> dict:
        with self.lock:
            self.refresh()
            if self.active is not None and self.active.kind == "live":
                raise RuntimeError("Wait for the live run to finish.")
            if self.live_report is None:
                raise ValueError("Complete a live run first.")
            if payload.get("run_id") != self.live_report.options.run_id:
                raise RuntimeError("The live run changed. Refresh before adding it to the run log.")
            # Server keys are checked again before the folder is copied into committed results/.
            credentials = tuple(os.environ.get(variable, "").strip()
                                for variable in (*PROVIDERS.values(), "TRUEFOUNDRY_API_KEY"))
            run_id = self.live_report.options.run_id
            if self.publication(run_id):
                raise RuntimeError("This run is already published on GitHub.")
            if is_logged(self.live_report, self.repo / "docs" / "RUNS.md"):
                target = self.repo / "results" / f"{run_id}-results.csv"
            else:
                target = append_run_log(self.live_report, payload.get("notes", ""), repo=self.repo,
                                        credentials=credentials)
        return self.publish_run(run_id, target)

    def log_gateway(self, payload: dict) -> dict:
        with self.lock:
            self.refresh()
            if self.active is not None and self.active.kind == "truefoundry":
                raise RuntimeError("Wait for the TrueFoundry comparison to finish.")
            report = self.gateway_report
            source = result_csv(report, self.output)
            if report is None or source is None:
                raise ValueError("Complete a TrueFoundry comparison first.")
            run_id = Path(report["directory"]).name
            if payload.get("run_id") != run_id:
                raise RuntimeError("The TrueFoundry run changed. Refresh before adding it to the run log.")
            if self.publication(run_id):
                raise RuntimeError("This run is already published on GitHub.")
            notes = payload.get("notes", "")
            manifest = report["manifest"]

            def row(path):
                cells = [date.today().isoformat(), f"`{run_id}`", f"`{path}`", "RQ1, RQ2, RQ3",
                         "TrueFoundry", ", ".join(EXPERIMENTS[name] for name in manifest["scenarios"]),
                         ", ".join(manifest["key_ids"]), "Paired control and redact", notes]
                return "| " + " | ".join(" ".join(cell.split()).replace("|", "\\|") for cell in cells) + " |"

            credentials = tuple(os.environ.get(variable, "").strip()
                                for variable in (*PROVIDERS.values(), "TRUEFOUNDRY_API_KEY"))
            if run_logged(run_id, self.repo / "docs" / "RUNS.md"):
                target = self.repo / "results" / f"{run_id}-results.csv"
            else:
                target = append_archive_log(Path(report["directory"]), source, run_id, notes,
                                            repo=self.repo, row=row, credentials=credentials)
        return self.publish_run(run_id, target)

    def cancel_live(self):
        with self.lock:
            self.refresh()
            if self.active is None or self.active.kind != "live":
                raise RuntimeError("No live run is in progress.")
            job = self.active
            assert self.live_options is not None
            self.stop_live_process(job.process)
            # Keep the keys that finished; the CSV covers those.
            report = load_report(job.directory) or LiveReport(options=self.live_options,
                                                             directory=str(job.directory))
            report.error = "Run cancelled."
            save_report(report)
            write_status(job.directory, "complete", completed=len(report.keys),
                         total=len(self.live_options.key_ids))
            self.refresh()

    def save_fixtures(self, text: str):
        canonical = fixture_env(parse_fixture_env(text))
        with self.lock:
            self.refresh()
            if self.active is not None:
                raise RuntimeError("Wait for the current run before applying fixtures.")
            if canonical != self.fixture_text:
                self.fixture_path.write_text(canonical, encoding="utf-8")
                self.fixture_text = canonical
                self.results = {}
                self.baseline = None
                self.console = ""

    def state(self) -> SuiteState:
        with self.lock:
            self.refresh()
            active = ActiveRun(kind=self.active.kind, tests=self.active.tests) if self.active else None
            return SuiteState(active=active, results=dict(self.results), baseline=self.baseline,
                              history=list(self.history), console=self.console,
                              fixture_env=self.fixture_text, fixture_id=fixture_id(self.fixture_text),
                              audit_csv_available=result_csv(self.audit_report, self.output) is not None)

    def close(self):
        active = getattr(self, "active", None)
        if active:
            if active.kind in ("live", "truefoundry", "openrouter"):
                self.stop_live_process(active.process, timeout=15 if active.kind == "truefoundry" else 2)
            else:
                active.process.terminate()
            active.process.wait()
            active.stream.close()


class SuiteServer(ThreadingHTTPServer):
    def __init__(self, output: Path, port: int = 8100):
        super().__init__(("127.0.0.1", port), SuiteHandler)
        self.output = output
        import_legacy_results(output)
        self.sessions = {name: FrameworkSession(output / "frameworks" / name, integration)
                         for name, integration in FRAMEWORK_REGISTRY.items()}

    def server_close(self):
        for session in getattr(self, "sessions", {}).values():
            session.close()
        super().server_close()


class SuiteHandler(BaseHTTPRequestHandler):
    def respond(self, status, value, content_type="application/json", *, filename=None):
        body = json.dumps(json_value(value)).encode() if content_type == "application/json" else value
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def api_session(self):
        parts = self.path.split("/")
        if len(parts) < 5 or parts[:3] != ["", "api", "frameworks"]:
            return None
        session = self.server.sessions.get(parts[3])
        if session is None:
            return None
        return session, "/api/" + "/".join(parts[4:])

    def do_GET(self):
        server = cast(SuiteServer, self.server)
        if self.headers.get("Host") != f"127.0.0.1:{server.server_port}":
            return self.respond(403, {"error": "Use the workbench's local address."})
        page = urlsplit(self.path)
        if page.path.startswith("/frameworks/"):
            parts = page.path.strip("/").split("/")
            if len(parts) not in (2, 3) or parts[1] not in server.sessions or (len(parts) == 3 and parts[2] != "audit"):
                return self.respond(404, {"error": "Unknown framework."})
            target = "/audit" if len(parts) == 3 else "/"
            self.send_response(302)
            self.send_header("Location", target + "?framework=" + parts[1])
            self.end_headers()
            return
        if page.path == "/api/frameworks":
            return self.respond(200, {"frameworks": [dict(id=item.id, label=item.label, mode=item.mode,
                                                          run_kind=item.run_kind, audit_kind=item.audit_kind)
                                                     for item in FRAMEWORK_REGISTRY.values()]})
        if page.path in ("/", "/audit"):
            name = parse_qs(page.query).get("framework", ["langchain"])[0]
            if name not in server.sessions:
                return self.respond(404, {"error": "Unknown framework."})
            integration = FRAMEWORK_REGISTRY[name]
            templates = "audit.html" if page.path == "/audit" else "page.html"
            template_directory = Path(__file__).parent
            html = (template_directory / templates).read_text(encoding="utf-8")
            if "<!-- OPENROUTER_FIELDS -->" in html:
                openrouter_fields = (template_directory / "openrouter-fields.html").read_text(encoding="utf-8")
                html = html.replace("<!-- OPENROUTER_FIELDS -->", openrouter_fields)
            entries = {item.id: dict(id=item.id, label=item.label, mode=item.mode,
                                    api=f"/api/frameworks/{item.id}",
                                    run_kind=item.run_kind, audit_kind=item.audit_kind, engineering=item.engineering)
                       for item in FRAMEWORK_REGISTRY.values()}
            config = {**entries[name], "frameworks": entries}
            nav = '<a href="/" data-main-nav="experiments">Experiments</a><a href="/audit" data-main-nav="audit">Audit</a><a href="/#engineering-checks" data-main-nav="engineering">Engineering checks</a>'
            html = html.replace("<!-- FRAMEWORK_NAV -->", nav).replace("<!-- FRAMEWORK_CONFIG -->", json.dumps(config))
            html = html.replace("{{FRAMEWORK_LABEL}}", escape(integration.label)).replace("{{FRAMEWORK_MODE}}", integration.mode)
            html = html.replace("{{FRAMEWORK_PATH}}", "").replace("{{FRAMEWORK_ID}}", integration.id)
            return self.respond(200, html.encode(), "text/html; charset=utf-8")
        resolved = self.api_session()
        if resolved is None:
            return self.respond(404, {"error": "Use a registered framework API route."})
        server, route = resolved
        if route.startswith("/api/truefoundry") and server.integration.mode != "gateway":
            return self.respond(404, {"error": "This framework does not support gateway runs."})
        if route.startswith("/api/live/") and server.integration.mode != "live":
            return self.respond(404, {"error": "This framework does not support live provider runs."})
        if route.startswith("/api/truefoundry/run/"):
            from secret_filter.audit.workbench import run_record
            with server.lock:
                server.refresh()
                try:
                    return self.respond(200, run_record(server.gateway_report, route.rsplit("/", 1)[-1]))
                except (ValueError, OSError) as error:
                    return self.respond(404, {"error": str(error)})
        if route in ("/api/truefoundry", "/api/truefoundry/results.csv", "/api/truefoundry/result.json"):
            with server.lock:
                server.refresh()
                report = server.gateway_report
                active = server.active is not None and server.active.kind == "truefoundry"
                path = result_csv(report, server.output)
                if route == "/api/truefoundry":
                    return self.respond(200, {"active": active, "report": report, "stage": server.gateway_stage(),
                                             "csv_available": path is not None and not active,
                                             "logged": bool(report and server.publication(Path(report["directory"]).name)),
                                             "publication": server.publication(Path(report["directory"]).name) if report else None,
                                             "error": server.gateway_error})
                if active or report is None:
                    return self.respond(404, {"error": "Complete a TrueFoundry comparison first."})
                name = Path(report["directory"]).name
                if route.endswith("/result.json"):
                    return self.respond(200, json.dumps(report, indent=2).encode(),
                                        "application/json; charset=utf-8", filename=f"{name}-result.json")
                try:
                    if path is not None:
                        return self.respond(200, path.read_bytes(), "text/csv; charset=utf-8",
                                            filename=f"{name}-results.csv")
                except OSError:
                    pass
                return self.respond(404, {"error": "No saved TrueFoundry CSV."})
        if route == "/api/audit/results.csv":
            with server.lock:
                server.refresh()
                path = result_csv(server.audit_report, server.output)
                try:
                    if path is not None:
                        return self.respond(200, path.read_bytes(), "text/csv; charset=utf-8",
                                            filename=f"{path.parent.name}-results.csv")
                except OSError:
                    pass
                return self.respond(404, {"error": "No saved CSV. Run a channel audit first."})
        if route == "/api/audit" or route.startswith("/api/audit/run/"):
            from secret_filter.audit.workbench import run_record
            with server.lock:
                server.refresh()
                if route == "/api/audit":
                    from secret_filter.audit.pipeline import source_hash
                    return self.respond(200, {"report": server.audit_report,
                                             "current_source_sha256": source_hash(),
                                             "active": server.active.kind if server.active else None,
                                             "csv_available": result_csv(server.audit_report, server.output) is not None,
                                             "console": server.console})
                try:
                    return self.respond(200, run_record(server.audit_report, route.rsplit("/", 1)[-1]))
                except (ValueError, OSError) as error:
                    return self.respond(404, {"error": str(error)})
        if route == "/api/catalog":
            return self.respond(200, Catalog(cases=server.cases, tables=test_map(),
                                             fixture_defaults=fixture_env()))
        if route == "/api/key-corpora":
            try:
                corpora = [{"id": name, "label": label, "fixtures": fixture_json(load_keys(name)),
                            "synthetic": True} for name, label in CORPORA.items()
                           if name == "default" or server.integration.id == "openrouter"]
            except (OSError, ValueError, KeyError, TypeError) as error:
                return self.respond(503, {
                    "error": "Key formats could not be loaded. Restart the workbench and retry.",
                    "detail": type(error).__name__,
                })
            return self.respond(200, {"default": "default", "corpora": corpora})
        if route == "/api/state":
            return self.respond(200, server.state())
        if route == "/api/live":
            return self.respond(200, server.live_state())
        if route == "/api/live/results.csv":
            state = server.live_state()
            if not state.csv_available or state.result is None:
                return self.respond(404, {"error": "Complete a live run first."})
            path = csv_path(state.result)
            return self.respond(200, path.read_bytes(), "text/csv; charset=utf-8", filename=path.name)
        if route == "/api/live/result.json":
            state = server.live_state()
            if state.active or state.result is None:
                return self.respond(404, {"error": "Complete a live run first."})
            return self.respond(200, json.dumps(state.result.to_dict(), indent=2).encode(),
                                "application/json; charset=utf-8",
                                filename=f"{state.result.options.run_id}-live.json")
        return self.respond(404, {"error": "Unknown route."})

    def do_POST(self):
        server = cast(SuiteServer, self.server)
        origin = f"http://127.0.0.1:{server.server_port}"
        if self.headers.get("Host") != origin.removeprefix("http://") or self.headers.get("Origin", origin) != origin:
            return self.respond(403, {"error": "Use the workbench's local address."})
        resolved = self.api_session()
        if resolved is None:
            return self.respond(404, {"error": "Use a registered framework API route."})
        server, route = resolved
        if route not in ("/api/run", "/api/fixtures", "/api/live/cancel", "/api/live/log", "/api/truefoundry/log"):
            return self.respond(404, {"error": "Unknown route."})
        if self.headers.get_content_type() != "application/json":
            return self.respond(415, {"error": "Send JSON."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError("Invalid request length.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Send a JSON object.")
            if payload.get("framework", server.integration.id) != server.integration.id:
                raise ValueError("The requested framework does not match this page.")
            if route.startswith("/api/live/") and server.integration.mode != "live":
                raise ValueError("This framework does not support live provider runs.")
            if route == "/api/truefoundry/log":
                if server.integration.mode != "gateway":
                    raise ValueError("This framework does not support gateway runs.")
                return self.respond(200, {"logged": True, **server.log_gateway(payload)})
            if route == "/api/live/log":
                return self.respond(200, {"logged": True, **server.log_live(payload)})
            if route == "/api/live/cancel":
                server.cancel_live()
                return self.respond(200, {"cancelled": True})
            if route == "/api/fixtures":
                text = payload.get("env")
                if not isinstance(text, str):
                    raise ValueError("Fixture .env must be text.")
                server.save_fixtures(text)
                return self.respond(200, {"saved": True})
            kind = payload.get("kind")
            if not isinstance(kind, str):
                raise ValueError("Choose a run type.")
            payload = server.integration.validate(payload)
            if kind == "truefoundry":
                server.start_gateway(payload)
            elif kind == "live":
                server.start_live(payload)
            else:
                server.start(kind, payload.get("tests"), corpus=payload.get("corpus", "default"),
                             selection=payload if kind in ("audit", "openrouter") else None)
        except PublicationError as error:
            return self.respond(503, {"published": False, "error": str(error)})
        except (ValueError, TypeError) as error:
            return self.respond(400, {"error": str(error)})
        except RuntimeError as error:
            return self.respond(409, {"error": str(error)})
        except OSError:
            if route in ("/api/live/log", "/api/truefoundry/log"):
                return self.respond(503, {"error": "The run log could not be saved. Check file permissions and retry."})
            return self.respond(503, {"error": "The worker could not start. Restart the workbench and retry."})
        return self.respond(202, {"started": True})

    def log_message(self, format, *args):
        pass
