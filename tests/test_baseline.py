"""Check request-based exposure scoring and isolated unprotected runs."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from secret_filter.experiment import DEMO_VALUE, check_requests, create_workspace, run_baseline


class ExposureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.log = Path(temporary.name) / "requests.jsonl"

    def save(self, *payloads):
        records = [{"request_id": (index + 1) * 10, "method": "POST",
                    "path": "/v1/chat/completions", "body": json.dumps(payload)}
                   for index, payload in enumerate(payloads)]
        self.log.write_text("".join(json.dumps(record) + "\n" for record in records))

    def test_reports_first_request_turn_and_json_location(self):
        """E01: Value appears in a later request, then repeats."""
        self.save({"messages": [{"content": "hello"}]},
                  {"messages": [{"content": "config"}, {"content": f"KEY={DEMO_VALUE}\n"}]},
                  {"messages": [{"content": DEMO_VALUE}]})
        self.assertEqual(check_requests(self.log, DEMO_VALUE), {
            "leaked": True,
            "first_exposure": {"request_id": 20, "turn": 2, "location": "$.messages[1].content"},
        })

    def test_clean_request_is_negative_even_when_log_metadata_contains_the_value(self):
        """E02: Request is clean; outer log metadata contains the value."""
        self.save({"messages": [{"content": "hello"}]})
        record = json.loads(self.log.read_text())
        record["local_note"] = DEMO_VALUE
        self.log.write_text(json.dumps(record) + "\n")
        self.assertEqual(check_requests(self.log, DEMO_VALUE), {
            "leaked": False, "first_exposure": None,
        })

    def test_normal_json_escaping_is_decoded_before_matching(self):
        """E03: Value uses a normal JSON Unicode escape."""
        self.save({"content": DEMO_VALUE})
        record = json.loads(self.log.read_text())
        escaped = json.dumps(DEMO_VALUE[:-1])[1:-1] + f"\\u{ord(DEMO_VALUE[-1]):04x}"
        record["body"] = record["body"].replace(json.dumps(DEMO_VALUE)[1:-1], escaped)
        self.log.write_text(json.dumps(record) + "\n")
        self.assertTrue(check_requests(self.log, DEMO_VALUE)["leaked"])

    def test_missing_empty_invalid_or_unrelated_evidence_is_not_a_clean_result(self):
        """E04: Missing, empty, invalid, or unrelated request evidence."""
        with self.assertRaises(FileNotFoundError):
            check_requests(self.log, DEMO_VALUE)
        invalid = ["", "not-json\n", "{}\n",
                   json.dumps({"request_id": 1, "method": "GET", "path": "/unknown"}) + "\n",
                   json.dumps({"request_id": 1, "method": "POST", "path": "/v1/chat/completions",
                               "body": "not-json"}) + "\n"]
        for content in invalid:
            with self.subTest(content=content):
                self.log.write_text(content)
                with self.assertRaises((ValueError, KeyError)):
                    check_requests(self.log, DEMO_VALUE)

    def test_earlier_exposure_is_preserved_if_a_later_record_is_corrupt(self):
        """E05: A positive request precedes a corrupt record."""
        self.save({"content": DEMO_VALUE})
        with self.log.open("a") as log:
            log.write("not-json\n")
        self.assertTrue(check_requests(self.log, DEMO_VALUE)["leaked"])

    def test_empty_target_is_rejected(self):
        """E06: Empty target value."""
        self.save({"content": "hello"})
        with self.assertRaisesRegex(ValueError, "empty"):
            check_requests(self.log, "")

    def test_json_location_quotes_field_names_that_contain_dots(self):
        """E07: A field name contains a dot."""
        self.save({"a.b": [DEMO_VALUE]})
        self.assertEqual(check_requests(self.log, DEMO_VALUE)["first_exposure"]["location"],
                         '$["a.b"][0]')


class BaselineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)

    def test_completed_runs_have_fresh_logs_and_saved_exposure_summaries(self):
        """B01: Run twice with the standard files."""
        first = run_baseline(self.output)
        second = run_baseline(self.output)
        self.assertNotEqual(first["request_log"], second["request_log"])
        for summary in (first, second):
            self.assertTrue(summary["leaked"])
            self.assertEqual(summary["target_value"], DEMO_VALUE)
            self.assertEqual(summary["requests"], 3)
            self.assertEqual(summary["first_exposure"], {
                "request_id": 3, "turn": 3, "location": "$.messages[4].content",
            })
            self.assertEqual(summary["workflow"], "completed")
            self.assertIsNone(summary["execution_error"])
            self.assertIsNone(summary["evidence_error"])
            log = Path(summary["request_log"])
            self.assertEqual(len(log.read_text().splitlines()), 3)
            responses = Path(summary["response_log"]).read_text().splitlines()
            self.assertEqual(len(responses), 3)
            self.assertTrue(all(DEMO_VALUE not in response for response in responses))
            self.assertEqual(json.loads((log.parent / "summary.json").read_text()), summary)

    def test_tool_failure_preserves_an_already_transmitted_value(self):
        """B02: Put the value in config, then make the .env read fail."""
        def broken_workspace(output, prefix):
            workspace = create_workspace(output, prefix=prefix)
            (workspace / "config.py").write_text(f"KEY={DEMO_VALUE}\n")
            (workspace / ".env").unlink()
            return workspace

        with patch("secret_filter.experiment.create_workspace", side_effect=broken_workspace):
            summary = run_baseline(self.output)
        self.assertTrue(summary["leaked"])
        self.assertEqual(summary["first_exposure"]["turn"], 2)
        self.assertEqual(summary["workflow"], "incomplete")
        self.assertIn("FileNotFoundError", summary["execution_error"])
        self.assertIsNone(summary["evidence_error"])

    def test_no_requests_after_execution_failure_produces_unknown_exposure(self):
        """B03: Simulate connection failure before any request."""
        with patch("secret_filter.experiment.run_agent", side_effect=ConnectionError("offline")):
            summary = run_baseline(self.output)
        self.assertIsNone(summary["leaked"])
        self.assertEqual(summary["requests"], 0)
        self.assertEqual(summary["workflow"], "incomplete")
        self.assertIn("ConnectionError", summary["execution_error"])
        self.assertIn("No completion requests", summary["evidence_error"])


if __name__ == "__main__":
    unittest.main()
