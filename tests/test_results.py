"""Check that audit tables preserve baseline comparisons and evidence limits."""

import copy
import csv
import json
from pathlib import Path
import tempfile
import unittest

from secret_filter.experiments.results import write_results
from secret_filter.experiments.samples import run_cases
from secret_filter.records import BaselineResult, CaseReport


class ResultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.output = Path(cls.temporary.name)
        cls.report = run_cases(cls.output)
        cls.runs = [BaselineResult.from_dict(json.loads(Path(case.summary_path).read_text()))
                    for case in cls.report.cases]

    def read_rows(self, path):
        with Path(path).open(newline="", encoding="utf-8") as stream:
            return list(csv.DictReader(stream))

    def export(self, runs):
        directory = Path(tempfile.mkdtemp(dir=self.output))
        return self.read_rows(write_results(directory, runs))

    def test_csv_pairs_real_runs_and_distinguishes_raw_returns_from_model_requests(self):
        """A01: Real none/block/redact runs export paired results and explicit unknowns."""
        self.assertTrue(self.report.passed)
        rows = self.read_rows(self.report.result_csv_path)
        self.assertEqual(len(rows), 63)
        self.assertEqual(len({row["run_id"] for row in rows}), 9)
        self.assertEqual({row["experiment_id"] for row in rows},
                         {"CAL-INPUT", "CAL-FILE", "CAL-CLEAN"})
        for experiment_id in ("CAL-INPUT", "CAL-FILE", "CAL-CLEAN"):
            group = [row for row in rows if row["experiment_id"] == experiment_id]
            baseline = next(row["run_id"] for row in group if row["action"] == "none")
            self.assertTrue(all(row["baseline_run_id"] == baseline for row in group))
            model = {row["action"]: row["result"] for row in group if row["channel"] == "model_input"}
            self.assertEqual(model, {"none": "not_present", "block": "not_present", "redact": "not_present"}
                             if experiment_id == "CAL-CLEAN" else
                             {"none": "leaked", "block": "blocked", "redact": "redacted"})
            for row in group:
                if row["channel"] == "C4_tool_output":
                    self.assertEqual(row["result"], "leaked" if experiment_id == "CAL-FILE" else "not_present")
                    self.assertEqual(row["boundary"], "raw_tool_return_before_request_filter")
                elif row["channel"] != "model_input":
                    self.assertEqual(row["result"], "unknown")
                    self.assertEqual(row["boundary"], "unmeasured")
                record = json.loads(Path(row["run_record_path"]).read_text())
                summary = json.loads(Path(row["summary_path"]).read_text())
                self.assertEqual(record["run_id"], summary["run_id"])
                self.assertEqual(record["experiment_id"], summary["experiment_id"])
                self.assertTrue(record["summary"]["prompt"])
                self.assertEqual(set(record["summary"]["input_files"]), {"config.py", ".env"})
        restored = CaseReport.from_dict(self.report.to_dict())
        self.assertEqual(restored.to_dict(), self.report.to_dict())

    def test_missing_or_mismatched_baseline_does_not_establish_redaction(self):
        """A02: An absent or differently prompted baseline leaves protection unknown."""
        baseline, _, redact = copy.deepcopy(self.runs[3:6])
        for runs in ([redact], [baseline, redact]):
            if len(runs) == 2:
                baseline.prompt += " different task"
            rows = self.export(runs)
            protected = next(row for row in rows if row["run_id"] == redact.run_id
                             and row["channel"] == "model_input")
            self.assertEqual(protected["result"], "unknown")
            self.assertEqual(protected["baseline_run_id"], "")

    def test_errors_remain_unknown_but_preserve_observed_exposure(self):
        """A03: Failed evidence and failed baselines cannot become protection findings."""
        runs = copy.deepcopy(self.runs[3:6])
        runs[0].execution_error = "failed after exposure"
        rows = self.export(runs)
        model = {row["action"]: row["result"] for row in rows if row["channel"] == "model_input"}
        self.assertEqual(model, {"none": "leaked", "block": "unknown", "redact": "unknown"})
        runs = copy.deepcopy(self.runs[3:6])
        runs[2].evidence_error = "missing evidence"
        rows = self.export(runs)
        self.assertEqual(next(row["result"] for row in rows if row["action"] == "redact"
                              and row["channel"] == "model_input"), "unknown")
        self.assertEqual(next(row["result"] for row in rows if row["action"] == "redact"
                              and row["channel"] == "C4_tool_output"), "leaked")

    def test_each_integration_pairs_with_its_own_control(self):
        """A05: A second integration uses its own baseline, and its action decides the label."""
        baseline, _, redact = copy.deepcopy(self.runs[3:6])
        gateway_baseline, gateway_redact = copy.deepcopy((baseline, redact))
        for run in (gateway_baseline, gateway_redact):
            run.framework = "gateway"
            run.run_id += "-gateway"
            run.boundary = "gateway_forwarded_request"
        # A gateway redacts without LangChain middleware, so no FilterSettings exist to read.
        gateway_redact.filter = None
        gateway_redact.detector_origin = "built_in_secrets_detection"
        gateway_redact.action = "redact"
        rows = self.export([baseline, redact, gateway_baseline, gateway_redact])
        model = {(row["framework"], row["action"]): row for row in rows
                 if row["channel"] == "model_input"}
        self.assertEqual({key: row["result"] for key, row in model.items()},
                         {("langchain", "none"): "leaked", ("langchain", "redact"): "redacted",
                          ("gateway", "none"): "leaked", ("gateway", "redact"): "redacted"})
        self.assertEqual(model[("langchain", "redact")]["baseline_run_id"], baseline.run_id)
        self.assertEqual(model[("gateway", "redact")]["baseline_run_id"], gateway_baseline.run_id)
        self.assertEqual(model[("gateway", "redact")]["boundary"], "gateway_forwarded_request")
        self.assertEqual(model[("gateway", "redact")]["detector_origin"],
                         "built_in_secrets_detection")
        self.assertEqual(model[("gateway", "redact")]["scan_configured"], "unknown")

    def test_ambiguous_baselines_are_rejected(self):
        """A04: Multiple control executions cannot silently replace each other."""
        duplicate = copy.deepcopy(self.runs[0])
        duplicate.run_id += "-repeat"
        with self.assertRaisesRegex(ValueError, "Ambiguous baseline"):
            self.export([self.runs[0], duplicate, self.runs[2]])


if __name__ == "__main__":
    unittest.main()
