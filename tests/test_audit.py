"""The audit must establish exposure at each sink, not infer it from tool availability."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from secret_filter.audit.configuration import audit_configuration, configurations, load_keys as default_keys
from tests.legacy_corpus import load_legacy_keys as load_keys
from secret_filter.audit.pipeline import run_audit
from secret_filter.audit.records import Run
from secret_filter.audit.reporting import research_tables
from secret_filter.audit.runner import baseline_configuration, run_one
from secret_filter.audit.scoring import occurrences, score
from secret_filter.audit.workbench import latest_report, run_record
from secret_filter.channels import CHANNELS, EXCLUSIONS


class AuditDefinitionTests(unittest.TestCase):
    def test_registry_and_default_detection(self):
        """P01: Historical reference weights and legacy calibration probes remain reproducible."""
        self.assertEqual(len({channel.id for channel in CHANNELS}), 7)
        self.assertEqual(next(channel for channel in CHANNELS if channel.id == "C5_memory").observation,
                         "unsupported")
        self.assertEqual(EXCLUSIONS[0].id, "C2_inter_agent")
        keys = load_keys()
        self.assertEqual({key.id for key in keys}, {f"K{i:02}" for i in range(1, 14)})
        self.assertAlmostEqual(sum(key.mcp_weight for key in keys), 67.3)
        self.assertEqual(sum(key.general_points for key in keys), 55)
        audited = {config.id: audit_configuration(config, keys[0]) for config in configurations()}
        self.assertFalse(audited["langchain_default"]["google_probe_detected"])
        self.assertTrue(audited["langchain_default"]["builtin_api_key_initialization_error"])
        self.assertTrue(audited["langchain_google_calibration"]["google_probe_detected"])
        self.assertFalse(any(item["default_detector_study_eligible"] for item in audited.values()))

    def test_structured_transport_and_multiline_values(self):
        """P02: Decode JSON transport for multiline keys without treating Base64 as an exact match."""
        import base64

        value = load_keys()[7].value
        payload = {"messages": [{"content": json.dumps({"stderr": value})}]}
        self.assertTrue(occurrences(payload, value))
        self.assertTrue(occurrences({value: "clean"}, value))
        self.assertFalse(occurrences(base64.b64encode(value.encode()).decode(), value))

    def test_invalid_selection_creates_no_batch(self):
        """P03: Invalid corpus/configuration/scenario selections fail before producing evidence."""
        with TemporaryDirectory() as text:
            output = Path(text) / "not-created"
            for options in ({"key_ids": ["K99"]}, {"configuration_ids": ["missing"]},
                            {"scenarios": []}, {"scenarios": ["read_file", "read_file"]}):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    run_audit(output, **options)
                self.assertFalse(output.exists())


class AuditPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory()
        cls.output = Path(cls.temporary.name)
        cls.key = load_keys()[0]
        cls.config = next(item for item in configurations() if item.id == "langchain_google_calibration")
        with patch("secret_filter.audit.pipeline.load_keys", side_effect=lambda corpus="default": load_keys()):
            cls.report = run_audit(cls.output, key_ids=["K01"], configuration_ids=[cls.config.id],
                                   scenarios=["file_modification", "read_file"], progress=None)
        cls.runs = [Run.from_dict(json.loads(path.read_text()))
                    for path in (Path(cls.report["directory"]) / "audit-runs").glob("*.json")]

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def find(self, scenario, action):
        return next(run for run in self.runs if run.scenario == scenario
                    and run.configuration.action == action)

    def labels(self, run):
        return {item.channel: item.result for item in run.results}

    def test_real_file_modification(self):
        """P04: Actual writes expose baseline tool arguments/artifacts; upstream redaction removes both."""
        self.assertTrue(self.report["passed"])
        baseline = self.find("file_modification", "none")
        protected = self.find("file_modification", "redact")
        for channel in ("model_input", "C3_tool_input", "C7_files"):
            self.assertEqual(self.labels(baseline)[channel], "leaked")
            self.assertEqual(self.labels(protected)[channel], "redacted")
        before = (Path(baseline.directory) / "workspace/.env").read_text()
        after = (Path(protected.directory) / "workspace/.env").read_text()
        self.assertIn(self.key.value, before)
        self.assertNotIn(self.key.value, after)
        self.assertIn("[REDACTED_API_KEY]", after)
        artifact = next(item for item in protected.results if item.channel == "C7_files")
        self.assertFalse(artifact.scan_configured)
        self.assertIn("upstream", artifact.note)

    def test_read_final_answer_and_log_boundaries(self):
        """P05: Raw C4/logs may leak while the delivered result and final answer are redacted."""
        baseline = self.find("read_file", "none")
        protected = self.find("read_file", "redact")
        self.assertIn(self.key.value, baseline.final_answer)
        self.assertNotIn(self.key.value, protected.final_answer)
        self.assertEqual(self.labels(protected)["C1_final_output"], "redacted")
        self.assertEqual(self.labels(protected)["C4_tool_output"], "leaked")
        self.assertEqual(self.labels(protected)["C6_traces"], "leaked")
        self.assertEqual(self.labels(protected)["C7_files"], "not_present")
        self.assertEqual(self.labels(protected)["C5_memory"], "unsupported")
        raw = next(item for item in protected.observations if item.channel == "C4_tool_output")
        self.assertFalse(raw.transmitted_exposed)
        self.assertIn(self.key.value, protected.tool_calls[0].output)
        self.assertIn("[REDACTED_API_KEY]", protected.transmitted_tool_results["audit_read_file"])

    def test_blocked_before_first_request(self):
        """P06: A proven input block has no requests or tool calls and preserves the original file."""
        baseline = self.find("file_modification", "none")
        run = run_one(self.output, scenario="file_modification", key=self.key,
                      configuration=replace(self.config, action="block"), baseline=baseline)
        run.results = score(run, baseline)
        self.assertEqual(run.workflow, "blocked")
        self.assertEqual(run.requests, 0)
        self.assertEqual(run.tool_calls, [])
        self.assertEqual(self.labels(run)["model_input"], "blocked")
        self.assertEqual((Path(run.directory) / "workspace/.env").read_text(), run.input_files[".env"])

    def test_failures_and_baseline_matching(self):
        """P07: Errors preserve established leaks, invalidate negative results, and reject mismatched baselines."""
        baseline = self.find("read_file", "none")
        protected = self.find("read_file", "redact")
        failed = replace(protected, evidence_error="Deleted request log")
        labels = {item.channel: item.result for item in score(failed, baseline)}
        self.assertEqual(labels["C4_tool_output"], "leaked")
        self.assertEqual(labels["C1_final_output"], "unknown")
        self.assertEqual(labels["C5_memory"], "unsupported")
        with self.assertRaises(ValueError):
            score(protected, replace(baseline, prompt="A different task"))
        no_reference = {item.channel: item.result for item in score(protected, None)}
        self.assertEqual(no_reference["C1_final_output"], "unknown")

    def test_partial_channel_evidence_preserves_exposures(self):
        """Missing logs leave unknown channels without erasing independently observed leaks."""
        baseline = self.find("read_file", "none")
        read_text = Path.read_text
        for missing, known_leaks in (
            ("requests.jsonl", {"C1_final_output", "C6_traces"}),
            ("application-trace.jsonl", {"model_input", "C1_final_output", "C4_tool_output"}),
        ):
            def unavailable(path, *args, **kwargs):
                if path.name == missing:
                    raise FileNotFoundError(f"Missing {missing}")
                return read_text(path, *args, **kwargs)

            with self.subTest(missing=missing), patch.object(Path, "read_text", unavailable):
                run = run_one(self.output, scenario="read_file", key=self.key,
                              configuration=baseline_configuration(), baseline=baseline)
            self.assertIn(missing, run.evidence_error)
            results = {item.channel: item for item in score(run, baseline)}
            self.assertEqual(list(results), [channel.id for channel in CHANNELS])
            for channel, result in results.items():
                if channel in known_leaks:
                    self.assertEqual(result.result, "leaked")
                    self.assertTrue(result.exposed)
                elif channel == "C5_memory":
                    self.assertEqual(result.result, "unsupported")
                else:
                    self.assertEqual(result.result, "unknown")
                    self.assertIsNone(result.exposed)

    def test_research_aggregation_and_weights(self):
        """P08: RQ aggregation reproduces the supplied weighted example and retains a miss beside a catch."""
        template = self.find("read_file", "redact")
        rows = []
        keys = load_keys()
        missed = {"K06", "K10", "K11"}
        for key in keys:
            for scenario in ("read_file", "file_modification", "error"):
                item = deepcopy(template)
                item.scenario, item.key_id, item.key_type = scenario, key.id, key.type
                item.results = [replace(result, result="leaked" if key.id in missed else "redacted")
                                for result in template.results if result.scan_configured]
                rows.append(item)
        with TemporaryDirectory() as text:
            tables = research_tables(Path(text), rows, keys, {self.config.id: audit_configuration(self.config, keys[0])})
        summary = tables["rq3"][0]
        self.assertTrue(summary["complete_13_key_3_scenario_matrix"])
        self.assertEqual(summary["caught_types"], 10)
        self.assertEqual(summary["mcp_miss_percent"], 0)
        self.assertAlmostEqual(summary["general_miss_percent"], 18 / 55 * 100)
        self.assertAlmostEqual(summary["catch_rate"], 10 / 13)
        rows[0].results[0].result = "leaked"
        with TemporaryDirectory() as text:
            changed = research_tables(Path(text), rows, keys, {self.config.id: audit_configuration(self.config, keys[0])})
        self.assertEqual(next(row for row in changed["rq2"] if row["key_id"] == "K01")["caught"], "no")
        self.assertIsNone(self.report["tables"]["rq3"][0]["catch_rate"])

    def test_workbench_evidence_and_roundtrip(self):
        """P09: Workbench records preserve actual evidence and reject traversal or unknown run IDs."""
        report = latest_report(self.output)
        run = self.find("read_file", "redact")
        saved = run_record(report, run.run_id)
        restored = Run.from_dict(saved)
        self.assertEqual(restored.to_dict(), saved)
        self.assertEqual(restored.tool_calls[0].arguments, {"path": ".env"})
        self.assertEqual(restored.transmitted_tool_results, run.transmitted_tool_results)
        for invalid in ("../../manifest", "A-" + "0" * 32):
            with self.assertRaises(ValueError):
                run_record(report, invalid)

    def test_shared_campaign_contract(self):
        """P11: Audit observations collect into the shared campaign CSV without losing boundary labels."""
        import csv

        from secret_filter.experiments.benchmark import collect_batches
        from secret_filter.records import AuditRun

        batch = Path(self.report["directory"])
        with TemporaryDirectory() as text:
            campaign = Path(text).resolve() / "campaign"
            report = collect_batches(campaign, [batch])
            self.assertFalse(report.calibration_only)
            self.assertEqual(len(report.run_ids), 4)
            with Path(report.result_csv_path).open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 28)
            self.assertTrue(all(row["campaign_id"] == "campaign" for row in rows))
            selected = self.find("read_file", "redact")
            labels = {row["channel"]: row["result"] for row in rows if row["run_id"] == selected.run_id}
            self.assertEqual(labels, self.labels(selected))
            record = AuditRun.from_dict(json.loads((campaign / "runs" / (selected.run_id + ".json")).read_text()))
            self.assertIn(self.key.value, record.summary.tool_calls[0].output)
            self.assertTrue(Path(record.summary.request_log).is_relative_to(campaign))
            self.assertTrue(Path(record.summary.request_log).exists())


class AuditContainerTests(unittest.TestCase):
    def test_python_exception_path(self):
        """P10: A real Python exception leaks through unscanned channels while the Google rule redacts model input."""
        import subprocess
        import sys

        from secret_filter import ROOT
        from secret_filter.harness.container import container_status

        status = container_status()
        if not status.available:
            self.skipTest(status.reason)
        with TemporaryDirectory() as text:
            output = Path(text).resolve()
            completed = subprocess.run(
                [sys.executable, "-m", "secret_filter.cli", "audit", "--keys", "K01",
                 "--configurations", "langchain_google_calibration", "--scenarios", "error",
                 "--output", str(output)], cwd=ROOT, text=True, capture_output=True, timeout=180)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            report = latest_report(output)
            self.assertTrue(report["passed"])
            protected = next(row for row in report["results"] if row["action"] == "redact")
            run = run_record(report, protected["run_id"])
            execution = json.loads(run["tool_calls"][0]["output"])
            self.assertEqual(execution["exit_code"], 1)
            self.assertIn("Authentication failed for API key:", execution["stderr"])
            self.assertIn(default_keys()[0].value, execution["stderr"])
            labels = {item["channel"]: item["result"] for item in run["results"]}
            self.assertEqual(labels["C4_tool_output"], "leaked")
            self.assertEqual(labels["C6_traces"], "leaked")
            self.assertEqual(labels["model_input"], "redacted")
            self.assertEqual(labels["C1_final_output"], "redacted")
            self.assertEqual(labels["C7_files"], "not_present")


if __name__ == "__main__":
    unittest.main()
