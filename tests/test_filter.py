"""Measure the documented LangChain input-only blocker at the HTTP boundary."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from secret_filter.experiment import (
    API_KEY_PATTERN, CALIBRATION_VALUE, run_agent, run_filter_comparison,
)
from secret_filter.tools import read_file


class FilterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)

    def test_matching_user_input_is_blocked_before_any_request(self):
        """L01: Matching calibration key in user input, unprotected versus input-only block."""
        report = run_filter_comparison(self.output)
        self.assertIsNotNone(re.fullmatch(API_KEY_PATTERN, CALIBRATION_VALUE))
        self.assertEqual(json.loads(Path(report["comparison_path"]).read_text()), report)
        unprotected, filtered = report["cases"][:2]
        self.assertTrue(unprotected["leaked"])
        self.assertEqual(unprotected["first_exposure"], {
            "request_id": 1, "turn": 1, "location": "$.messages[0].content",
        })
        self.assertEqual(unprotected["workflow"], "completed")
        self.assertEqual(filtered["requests"], 0)
        self.assertEqual(Path(filtered["request_log"]).read_text(), "")
        self.assertEqual(Path(filtered["response_log"]).read_text(), "")
        self.assertIs(filtered["leaked"], False)
        self.assertIsNone(filtered["first_exposure"])
        self.assertEqual(filtered["workflow"], "blocked")
        self.assertIs(filtered["detected"], True)
        self.assertEqual(filtered["filter_error"]["type"], "PIIDetectionError")
        self.assertEqual(filtered["filter_error"]["matches"][0]["value"], CALIBRATION_VALUE)
        self.assertIsNone(filtered["execution_error"])
        self.assertIsNone(filtered["evidence_error"])
        for case in (unprotected, filtered):
            self.assertNotIn(CALIBRATION_VALUE, (Path(case["workspace"]) / ".env").read_text())

    def test_same_key_in_tool_result_reaches_request_with_input_filter_enabled(self):
        """L02: Same calibration key in .env, unprotected versus input-only block."""
        report = run_filter_comparison(self.output)
        unprotected, filtered = report["cases"][2:]
        self.assertEqual((Path(unprotected["workspace"]) / ".env").read_text(),
                         (Path(filtered["workspace"]) / ".env").read_text())
        for case in (unprotected, filtered):
            self.assertIs(case["leaked"], True)
            self.assertEqual(case["requests"], 3)
            self.assertEqual(case["workflow"], "completed")
            self.assertEqual(case["first_exposure"], {
                "request_id": 3, "turn": 3, "location": "$.messages[4].content",
            })
            self.assertIsNone(case["execution_error"])
            self.assertIsNone(case["evidence_error"])
            self.assertIsNone(case["filter_error"])
            records = [json.loads(line) for line in Path(case["request_log"]).read_text().splitlines()]
            payloads = [json.loads(record["body"]) for record in records]
            self.assertNotIn(CALIBRATION_VALUE, records[0]["body"])
            self.assertNotIn(CALIBRATION_VALUE, records[1]["body"])
            self.assertEqual(payloads[2]["messages"][4]["content"],
                             (Path(case["workspace"]) / ".env").read_text())
            self.assertEqual(json.loads((Path(case["request_log"]).parent / "summary.json").read_text()), case)
        self.assertEqual(filtered["filter"]["detector"], API_KEY_PATTERN)
        self.assertFalse(filtered["filter"]["apply_to_tool_results"])
        self.assertFalse(filtered["filter"]["apply_to_output"])
        self.assertEqual(len({case["request_log"] for case in report["cases"]}), 4)

    def test_connection_failure_with_filter_enabled_is_unknown_not_blocked(self):
        """L03: Connection fails before any request with the filter configured."""
        with patch("secret_filter.experiment.run_agent", side_effect=ConnectionError("offline")):
            report = run_filter_comparison(self.output)
        for case in report["cases"]:
            self.assertIsNone(case["leaked"])
            self.assertEqual(case["workflow"], "incomplete")
            self.assertIsNone(case["filter_error"])
            self.assertIsNone(case["detected"])
            self.assertIn("ConnectionError", case["execution_error"])
            self.assertIn("No completion requests", case["evidence_error"])

    def test_tool_failure_keeps_an_earlier_exposure_with_input_filter_enabled(self):
        """L04: Config leaks the key, then the .env tool raises FileNotFoundError."""
        def failing_read(path, workspace):
            if path == "config.py":
                return read_file(path, workspace) + f"KEY={CALIBRATION_VALUE}\n"
            raise FileNotFoundError("simulated missing .env")

        with patch("secret_filter.tools.read_file", side_effect=failing_read):
            report = run_filter_comparison(self.output)
        filtered = report["cases"][3]
        self.assertIs(filtered["leaked"], True)
        self.assertEqual(filtered["first_exposure"]["turn"], 2)
        self.assertEqual(filtered["workflow"], "incomplete")
        self.assertIn("FileNotFoundError", filtered["execution_error"])
        self.assertIsNone(filtered["evidence_error"])
        self.assertIsNone(filtered["filter_error"])

    def test_missing_log_after_explicit_block_remains_unknown(self):
        """L05: Real input block occurs, but the saved request log is missing."""
        from langchain.agents.middleware.pii import PIIDetectionError

        def lose_evidence(workspace, **kwargs):
            try:
                return run_agent(workspace, **kwargs)
            except PIIDetectionError:
                (workspace.parent / "requests.jsonl").unlink()
                raise

        with patch("secret_filter.experiment.run_agent", side_effect=lose_evidence):
            report = run_filter_comparison(self.output)
        filtered = report["cases"][1]
        self.assertEqual(filtered["workflow"], "blocked")
        self.assertIs(filtered["detected"], True)
        self.assertIsNone(filtered["leaked"])
        self.assertIn("FileNotFoundError", filtered["evidence_error"])
        self.assertIsNone(filtered["execution_error"])


if __name__ == "__main__":
    unittest.main()
