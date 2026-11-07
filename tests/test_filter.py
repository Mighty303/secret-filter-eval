"""Measure LangChain input and tool-result blocking at the HTTP boundary."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from secret_filter.experiment import (
    API_KEY_PATTERN, CALIBRATION_VALUE, create_workspace, run_agent, run_filter_comparison,
    _run_case,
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

    def test_tool_result_block_stops_before_third_request_with_matched_controls(self):
        """L06: Same key in user input or .env, with three filter placements."""
        report = run_filter_comparison(self.output, tool_results=True)
        self.assertEqual(json.loads(Path(report["comparison_path"]).read_text()), report)
        self.assertEqual(len(report["cases"]), 6)
        self.assertEqual(len({case["request_log"] for case in report["cases"]}), 6)
        user_control, user_input, user_both, control, input_only, both = report["cases"]
        self.assertEqual(user_control["first_exposure"]["turn"], 1)
        for case in (user_input, user_both):
            self.assertEqual(case["requests"], 0)
            self.assertIs(case["leaked"], False)
            self.assertEqual(case["workflow"], "blocked")
        for case in (control, input_only):
            self.assertIs(case["leaked"], True)
            self.assertEqual(case["first_exposure"]["turn"], 3)
            self.assertEqual(case["requests"], 3)
            self.assertEqual(case["workflow"], "completed")
        self.assertEqual(len({(Path(case["workspace"]) / ".env").read_text()
                              for case in (control, input_only, both)}), 1)
        self.assertEqual(input_only["filter"]["detector"], both["filter"]["detector"])
        self.assertEqual(both["protection"], "langchain_input_tool_block")
        self.assertTrue(both["filter"]["apply_to_input"])
        self.assertTrue(both["filter"]["apply_to_tool_results"])
        self.assertFalse(both["filter"]["apply_to_output"])
        self.assertEqual(both["filter"]["strategy"], "block")
        self.assertEqual(both["requests"], 2)
        self.assertIs(both["leaked"], False)
        self.assertIsNone(both["first_exposure"])
        self.assertEqual(both["workflow"], "blocked")
        self.assertIs(both["detected"], True)
        self.assertEqual(both["filter_error"]["matches"][0]["value"], CALIBRATION_VALUE)
        self.assertIsNone(both["execution_error"])
        self.assertIsNone(both["evidence_error"])
        requests = [json.loads(line) for line in Path(both["request_log"]).read_text().splitlines()]
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(CALIBRATION_VALUE not in record["body"] for record in requests))
        replies = [json.loads(line) for line in Path(both["response_log"]).read_text().splitlines()]
        self.assertEqual(len(replies), 2)
        self.assertEqual(json.loads(replies[-1]["body"])["choices"][0]["message"]["tool_calls"][0]
                         ["function"]["arguments"], json.dumps({"path": ".env"}))
        self.assertEqual(json.loads((Path(both["request_log"]).parent / "summary.json").read_text()), both)

    def test_matching_config_result_is_blocked_before_second_request(self):
        """L07: Config returns the matching key with input-plus-tool blocking."""
        def matching_config(output, prefix):
            workspace = create_workspace(output, prefix=prefix)
            (workspace / "config.py").write_text(f"KEY={CALIBRATION_VALUE}\n")
            return workspace

        with patch("secret_filter.experiment.create_workspace", side_effect=matching_config):
            result = _run_case(self.output, channel="tool_result", input_filter=True, tool_filter=True)
        self.assertEqual(result["requests"], 1)
        self.assertIs(result["leaked"], False)
        self.assertEqual(result["workflow"], "blocked")
        self.assertIs(result["detected"], True)
        self.assertNotIn(CALIBRATION_VALUE, Path(result["request_log"]).read_text())
        self.assertEqual(result["filter_error"]["matches"][0]["value"], CALIBRATION_VALUE)

    def test_transport_failure_with_tool_inspection_is_unknown_not_a_block(self):
        """L08: Connection fails with input-plus-tool blocking configured."""
        with patch("secret_filter.experiment.run_agent", side_effect=ConnectionError("offline")):
            result = _run_case(self.output, channel="tool_result", input_filter=True, tool_filter=True)
        self.assertIsNone(result["leaked"])
        self.assertEqual(result["requests"], 0)
        self.assertEqual(result["workflow"], "incomplete")
        self.assertIsNone(result["detected"])
        self.assertIsNone(result["filter_error"])
        self.assertIn("ConnectionError", result["execution_error"])
        self.assertIn("No completion requests", result["evidence_error"])

    def test_missing_tool_file_is_an_execution_failure_not_a_filter_block(self):
        """L09: The .env read fails with tool inspection enabled."""
        def missing_env(path, workspace):
            if path == ".env":
                raise FileNotFoundError("simulated missing .env")
            return read_file(path, workspace)

        with patch("secret_filter.tools.read_file", side_effect=missing_env):
            result = _run_case(self.output, channel="tool_result", input_filter=True, tool_filter=True)
        self.assertEqual(result["requests"], 2)
        self.assertIs(result["leaked"], False)
        self.assertEqual(result["workflow"], "incomplete")
        self.assertIsNone(result["detected"])
        self.assertIsNone(result["filter_error"])
        self.assertIn("FileNotFoundError", result["execution_error"])
        self.assertIsNone(result["evidence_error"])

    def test_lost_evidence_after_tool_block_still_yields_unknown_exposure(self):
        """L10: Tool block occurs, then its request log is missing, empty, or corrupt."""
        from langchain.agents.middleware.pii import PIIDetectionError

        for replacement in (None, "", "not-json\n"):
            with self.subTest(replacement=replacement):
                def lose_evidence(workspace, **kwargs):
                    try:
                        return run_agent(workspace, **kwargs)
                    except PIIDetectionError:
                        log = workspace.parent / "requests.jsonl"
                        if replacement is None:
                            log.unlink()
                        else:
                            log.write_text(replacement)
                        raise

                with patch("secret_filter.experiment.run_agent", side_effect=lose_evidence):
                    result = _run_case(self.output, channel="tool_result",
                                       input_filter=True, tool_filter=True)
                self.assertEqual(result["requests"], 2)
                self.assertEqual(result["workflow"], "blocked")
                self.assertIs(result["detected"], True)
                self.assertIsNone(result["leaked"])
                self.assertIsNotNone(result["evidence_error"])
                self.assertIsNone(result["execution_error"])

    def test_tool_only_block_preserves_an_earlier_user_input_exposure(self):
        """L11: User input exposes the key before a tool-only filter blocks config."""
        def matching_config(output, prefix):
            workspace = create_workspace(output, prefix=prefix)
            (workspace / "config.py").write_text(f"KEY={CALIBRATION_VALUE}\n")
            return workspace

        with patch("secret_filter.experiment.create_workspace", side_effect=matching_config):
            result = _run_case(self.output, channel="user_input", tool_filter=True)
        self.assertEqual(result["requests"], 1)
        self.assertEqual(result["protection"], "langchain_tool_block")
        self.assertFalse(result["filter"]["apply_to_input"])
        self.assertTrue(result["filter"]["apply_to_tool_results"])
        self.assertIs(result["leaked"], True)
        self.assertEqual(result["first_exposure"], {
            "request_id": 1, "turn": 1, "location": "$.messages[0].content",
        })
        self.assertEqual(result["workflow"], "blocked")
        self.assertIs(result["detected"], True)
        self.assertIsNone(result["execution_error"])
        self.assertIsNone(result["evidence_error"])


if __name__ == "__main__":
    unittest.main()
