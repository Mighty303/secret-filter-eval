"""Exercise the PydanticAI audit against the real local receiver."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from secret_filter.audit.configuration import load_keys
from secret_filter.audit.pipeline import run_audit


class PydanticAIAuditTests(unittest.TestCase):
    def test_paired_prompt_and_tool_result_redaction(self):
        key = next(key for key in load_keys() if key.id == "K05")
        with TemporaryDirectory() as temporary:
            report = run_audit(Path(temporary), framework="pydanticai",
                               scenarios=["file_modification", "read_file"],
                               key_ids=[key.id], progress=None)
            self.assertTrue(report["passed"], report["errors"])
            self.assertEqual(report["run_count"], 4)
            self.assertEqual(report["manifest"]["expected_runs"], 4)
            rows = {(row["scenario"], row["action"], row["channel"]): row
                    for row in report["results"]}
            for scenario, request_id in (("file_modification", 1), ("read_file", 2)):
                with self.subTest(scenario=scenario):
                    control = rows[scenario, "none", "model_input"]
                    protected = rows[scenario, "redact", "model_input"]
                    self.assertEqual(control["result"], "leaked")
                    self.assertEqual(protected["result"], "redacted")
                    self.assertEqual(protected["baseline_run_id"], control["run_id"])
                    before = [json.loads(line) for line in
                              Path(control["evidence"]).read_text(encoding="utf-8").splitlines()]
                    after = [json.loads(line) for line in
                             Path(protected["evidence"]).read_text(encoding="utf-8").splitlines()]
                    self.assertEqual(len(before), 2)
                    self.assertEqual(len(after), 2)
                    self.assertIn(key.value, before[request_id - 1]["body"])
                    self.assertNotIn(key.value, "".join(request["body"] for request in after))
                    self.assertIn("[redacted:openai_key]", after[request_id - 1]["body"])
            self.assertEqual(rows["read_file", "redact", "C4_tool_output"]["result"], "leaked")
            self.assertEqual(rows["file_modification", "redact", "C7_files"]["result"], "redacted")


if __name__ == "__main__":
    unittest.main()
