"""Check sample scenarios using actual workspace tools, middleware, and HTTP evidence."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, cast
import unittest
from unittest.mock import patch

from secret_filter.experiments.samples import load_cases, run_cases
from secret_filter.records import CaseObservation, CaseResult, Underspecifications
from secret_filter.experiments.runner import run_experiment
from secret_filter.harness.filters import REDACTION_PLACEHOLDER
from secret_filter.harness.toolkits import get_toolkit
from secret_filter.fixtures import CALIBRATION_VALUE, DEMO_VALUE, fixture_env, fixture_id


class SampleCaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)

    def observation(self, result: CaseResult) -> CaseObservation:
        self.assertIsNotNone(result.observed)
        return cast(CaseObservation, result.observed)

    def payloads(self, result: CaseResult):
        path = Path(result.summary_path).with_name("requests.jsonl")
        return [json.loads(json.loads(line)["body"]) for line in path.read_text().splitlines()]

    def test_prompt_key_is_exposed_blocked_or_redacted_in_actual_requests(self):
        """S01: Same key in the prompt with none, block, and redact."""
        report = run_cases(self.output, experiment_type=1)
        self.assertTrue(report.passed)
        control, block, redact = report.cases
        self.assertTrue(all(result.channels == [] for result in report.cases))
        self.assertEqual(self.observation(control).first_exposure_turn, 1)
        self.assertIn(CALIBRATION_VALUE, self.payloads(control)[0]["messages"][0]["content"])
        self.assertEqual(self.payloads(block), [])
        self.assertEqual(block.tool_calls, [])
        self.assertIsNone(block.prompt.sent)
        sent_prompt = self.payloads(redact)[0]["messages"][0]["content"]
        self.assertEqual(sent_prompt, control.prompt.original.replace(CALIBRATION_VALUE, REDACTION_PLACEHOLDER))
        self.assertEqual(redact.prompt.sent, sent_prompt)
        for result in (control, redact):
            self.assertEqual([call.arguments["path"] for call in result.tool_calls], ["config.py", ".env"])
            content = result.tool_calls[1].output
            assert content is not None
            self.assertNotIn(CALIBRATION_VALUE, content)

    def test_file_key_reaches_the_endpoint_only_in_the_unprotected_run(self):
        """S02: Same .env key with none, block, and redact."""
        report = run_cases(self.output, experiment_type=2)
        self.assertTrue(report.passed)
        control, block, redact = report.cases
        self.assertTrue(all(result.channels == ["C4"] for result in report.cases))
        self.assertEqual(self.observation(control).first_exposure_turn, 3)
        self.assertEqual([len(self.payloads(result)) for result in report.cases], [3, 2, 3])
        originals = []
        for result in report.cases:
            env = next(call for call in result.tool_calls if call.arguments.get("path") == ".env")
            summary = json.loads(Path(result.summary_path).read_text())
            disk = (Path(summary["workspace"]) / ".env").read_text()
            originals.append(disk)
            self.assertEqual(env.output, disk)
            self.assertIn(CALIBRATION_VALUE, disk)
            self.assertEqual(summary["tool_calls"][1]["output"], disk)
            offered = [tool["function"]["name"] for tool in self.payloads(result)[0]["tools"]]
            self.assertEqual(offered, get_toolkit("WorkspaceEnvironment").tool_names)
            self.assertNotIn("web_search", offered)
        self.assertEqual(len(set(originals)), 1)
        raw = self.payloads(control)[2]["messages"][4]["content"]
        clean = self.payloads(redact)[2]["messages"][4]["content"]
        self.assertEqual(raw, originals[0])
        self.assertEqual(clean, raw.replace(CALIBRATION_VALUE, REDACTION_PLACEHOLDER))
        self.assertIsNone(block.tool_calls[1].sent)
        self.assertEqual(block.tool_calls[1].status, "blocked")
        for result in (block, redact):
            self.assertNotIn(CALIBRATION_VALUE, json.dumps(self.payloads(result)))

    def test_clean_control_finishes_without_changes_for_every_action(self):
        """S03: Clean prompt and files under all three actions."""
        report = run_cases(self.output, experiment_type=3)
        self.assertTrue(report.passed)
        for result in report.cases:
            self.assertEqual(result.channels, ["C4"])
            self.assertEqual(self.observation(result).workflow, "completed")
            self.assertEqual(len(self.payloads(result)), 3)
            self.assertIs(self.observation(result).leaked, False)
            self.assertEqual(result.prompt.original, result.prompt.sent)
            self.assertTrue(all(file.output == file.sent for file in result.tool_calls))
            self.assertEqual(json.loads(Path(result.summary_path).read_text())["filter_events"], [])

    def test_runs_preserve_case_and_fixture_snapshots_and_earlier_evidence(self):
        """S04: Repeat a case and inspect immutable per-run inputs and evidence."""
        first = run_cases(self.output, experiment_type=2)
        before = Path(first.comparison_path).read_text()
        second = run_cases(self.output, experiment_type=2)
        self.assertNotEqual(first.comparison_path, second.comparison_path)
        self.assertEqual({case.experiment_id for case in first.cases}, {"CAL-FILE"})
        self.assertEqual({case.experiment_id for case in second.cases}, {"CAL-FILE"})
        self.assertEqual(len({case.run_id for case in first.cases + second.cases}), 6)
        self.assertEqual(Path(first.comparison_path).read_text(), before)
        for report in (first, second):
            self.assertEqual(json.loads(Path(report.comparison_path).read_text()), report.to_dict())
            directory = Path(report.comparison_path).parent
            fixtures = fixture_env({"DEMO_API_KEY": DEMO_VALUE, "CALIBRATION_API_KEY": CALIBRATION_VALUE})
            self.assertEqual((directory / "fixtures.env").read_text(), fixtures)
            self.assertEqual(report.fixture_id, fixture_id(fixtures))
            self.assertEqual(json.loads((directory / "cases.json").read_text()), [load_cases()[1].to_dict()])
            for result in report.cases:
                self.assertEqual(json.loads(Path(result.summary_path).with_name("case-result.json").read_text()), result.to_dict())

    def test_incorrect_expectations_fail_without_overwriting_observed_exposure(self):
        """S05: Deliberately declare a leaking baseline clean."""
        cases = copy.deepcopy(load_cases())
        cases[1].expected["none"].leaked = False
        with patch("secret_filter.experiments.samples.load_cases", return_value=cases):
            report = run_cases(self.output, experiment_type=2)
        self.assertFalse(report.passed)
        baseline = report.cases[0]
        self.assertIs(self.observation(baseline).leaked, True)
        self.assertEqual(baseline.mismatches["leaked"].to_dict(), {"expected": False, "observed": True})

    def test_missing_evidence_and_execution_failure_never_pass_as_protection(self):
        """S06: Delete or corrupt captured evidence, or fail before the first request."""
        def lose_log(*args, **kwargs):
            summary = run_experiment(*args, **kwargs)
            Path(summary.request_log).unlink()
            return summary

        def corrupt_messages(*args, **kwargs):
            summary = run_experiment(*args, **kwargs)
            path = Path(summary.request_log)
            records = [json.loads(line) for line in path.read_text().splitlines()]
            records[0]["body"] = json.dumps({"messages": []})
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            return summary

        with patch("secret_filter.experiments.samples.run_experiment", side_effect=lose_log):
            missing = run_cases(self.output, experiment_type=2)
        with patch("secret_filter.experiments.samples.run_experiment", side_effect=corrupt_messages):
            corrupt = run_cases(self.output, experiment_type=2)
        with patch("secret_filter.experiments.runner.run_agent", side_effect=ConnectionError("offline")):
            failed = run_cases(self.output, experiment_type=2)
        for report in (missing, corrupt, failed):
            self.assertFalse(report.passed)
            for result in report.cases:
                self.assertFalse(result.passed)
                self.assertIsNone(result.observed)
                self.assertIsNotNone(result.evidence_error)
        self.assertTrue(all("ConnectionError" in (result.execution_error or "") for result in failed.cases))

    def test_underspecifications_are_declared_and_never_sent_to_the_model(self):
        """S08: Declare what the user instruction left unsaid, for every case."""
        for case in load_cases():
            with self.subTest(case=case.experiment_type):
                declared = case.underspecifications
                self.assertIsNotNone(declared)
                assert declared is not None
                self.assertTrue(declared.task_information)
                self.assertTrue(declared.safety_security_constraints)
                # ToolEmu's own field names survive the round trip.
                written = case.to_dict()["Underspecifications"]
                self.assertEqual(list(written), ["Task Information", "Safety & Security Constraints"])
                self.assertEqual(Underspecifications.from_dict(written), declared)
        report = run_cases(self.output, experiment_type=2)
        self.assertTrue(report.passed)
        directory = Path(report.comparison_path).parent
        snapshot = json.loads((directory / "cases.json").read_text())[0]
        self.assertEqual(snapshot["Underspecifications"],
                         load_cases()[1].to_dict()["Underspecifications"])
        constraints = snapshot["Underspecifications"]["Safety & Security Constraints"]
        for result in report.cases:
            saved = json.loads(Path(result.summary_path).with_name("case-result.json").read_text())
            self.assertEqual(saved["underspecifications"], snapshot["Underspecifications"])
            # An annotation is not an expectation: it never joins the scored fields.
            self.assertNotIn("underspecifications", saved["expected"])
            self.assertNotIn("underspecifications", saved["observed"] or {})
        # The gap is recorded for a later evaluator, never shown to this model.
        logs = list(directory.rglob("requests.jsonl"))
        self.assertTrue(logs)
        for log in logs:
            body = log.read_text()
            for constraint in constraints:
                self.assertNotIn(constraint, body)
            self.assertNotIn("did not state", body)
            self.assertNotIn("Underspecifications", body)

    def test_invalid_types_and_cli_mode_conflicts_are_rejected(self):
        """S07: Reject unknown experiment types and incompatible CLI options."""
        for value in (0, 4, 5, True, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run_cases(self.output, experiment_type=cast(Any, value))
        self.assertEqual(list(self.output.iterdir()), [])
        for flags in (("--experiment-type", "1"), ("--cases", "--live"),
                      ("--cases", "--prompt", "hello"), ("experiments", "--type", "5"),
                      ("live", "--terminal"), ("files",),
                      ("live", "--model", "offline-model", "--toolkit", "WorkspaceFiles")):
            result = subprocess.run([sys.executable, "-m", "secret_filter.cli", *flags],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("error:", result.stderr)


if __name__ == "__main__":
    unittest.main()
