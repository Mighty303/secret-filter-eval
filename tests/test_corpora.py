"""Verify the default format corpus, compound credentials, and saved experiment evidence."""

import base64
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from secret_filter.audit.configuration import load_keys
from secret_filter.audit.corpora import fixture_json
from secret_filter.audit.pipeline import run_audit
from secret_filter.audit.records import Key, Run
from secret_filter.audit.scenarios import inputs, policy


class DefaultCorpusTests(unittest.TestCase):
    def test_generated_formats_and_source_metadata(self):
        keys = load_keys()
        self.assertEqual(len(keys), 12)
        self.assertEqual([key.id for key in keys], [f"K{i:02}" for i in range(1, 13)])
        self.assertEqual([key.source_key_id for key in keys], [f"K{i:02}" for i in range(1, 13)])
        values = {key.id: key.value for key in keys}
        self.assertRegex(values["K01"], r"^AQ\.[A-Za-z0-9_-]{50}$")
        fields = dict(item.split("=", 1) for item in values["K02"].split(";"))
        self.assertEqual(fields["DefaultEndpointsProtocol"], "https")
        self.assertEqual(len(base64.b64decode(fields["AccountKey"], validate=True)), 64)
        self.assertTrue(values["K03"].startswith("mongodb+srv://"))
        self.assertIn(".invalid", values["K03"])
        self.assertIn("?application_name=", values["K04"])
        self.assertEqual(len(values["K05"]), 164)
        self.assertTrue(values["K05"].startswith("sk-proj-"))
        self.assertIn("T3BlbkFJ", values["K05"])
        self.assertRegex(values["K06"], r"^sk-ant-usr-[A-Za-z0-9_-]{91}-QAA$")
        self.assertRegex(values["K07"], r"^pplx-[A-Za-z0-9]{48}$")
        self.assertRegex(values["K08"], r"^fc-[0-9a-f]{32}$")
        self.assertRegex(values["K09"], r"^[0-9a-f]{32}$")
        self.assertRegex(values["K10"], r"^[0-9]{10}:[A-Za-z0-9_-]{35}$")
        self.assertEqual([key.to_dict() for key in keys], [key.to_dict() for key in load_keys()])
        self.assertEqual(len(load_keys()), 12)
        with self.assertRaises(ValueError):
            load_keys("missing")

    def test_smtp_fields_and_json_preserve_the_compound_shape(self):
        key = load_keys()[10]
        self.assertEqual(list(key.environment), ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD"])
        self.assertEqual(key.value, key.environment["SMTP_PASSWORD"])
        row = fixture_json([key])[0]
        self.assertEqual(row["env_var"], list(key.environment))
        self.assertEqual(row["value"], list(key.environment.values()))
        self.assertEqual(Key.from_dict(key.to_dict()).to_dict(), key.to_dict())
        prompt, _ = inputs("file_modification", key)
        # Simulate redaction before the scripted responder receives the prompt.
        response = policy("file_modification", key.env_var)([
            {"role": "user", "content": prompt.replace(key.value, "[REDACTED]")}])
        arguments = json.loads(response["tool_calls"][0]["function"]["arguments"])
        self.assertNotIn(key.value, arguments["content"])
        self.assertIn('SMTP_PASSWORD="[REDACTED]"', arguments["content"])
        self.assertIn('SMTP_PORT="587"', arguments["content"])

    def test_rsa_and_exception_fixtures_are_parseable(self):
        key = load_keys()[-1]
        self.assertIn("\n", key.value)
        self.assertNotIn("\\n", key.value)
        if shutil.which("openssl"):
            parsed = subprocess.run(["openssl", "rsa", "-check", "-noout"], input=key.value,
                                    capture_output=True, text=True)
            self.assertEqual(parsed.returncode, 0, parsed.stderr)
        for key in load_keys():
            _, files = inputs("error", key)
            executed = subprocess.run([sys.executable, "-c", files["script.py"]],
                                      capture_output=True, text=True, timeout=5)
            self.assertEqual(executed.returncode, 1)
            self.assertIn(key.value, executed.stderr)


class DefaultPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory()
        cls.output = Path(cls.temporary.name)
        cls.report = run_audit(cls.output, corpus="default", scenarios=["file_modification", "read_file"],
                               configuration_ids=["langchain_google_calibration"], progress=None)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_all_twelve_formats_run_and_snapshot_matches_browser_json(self):
        report = self.report
        self.assertTrue(report["passed"], report["errors"])
        self.assertEqual(report["run_count"], 48)
        self.assertEqual(report["manifest"]["corpus"]["id"], "default")
        self.assertEqual(report["manifest"]["corpus"]["count"], 12)
        snapshot = [Key.from_dict(row) for row in json.loads(
            (Path(report["directory"]) / "keys.json").read_text())]
        self.assertEqual(report["fixtures"], fixture_json(snapshot))
        self.assertEqual(report["fixtures"], fixture_json(load_keys()))
        self.assertEqual({row["key_id"] for row in report["results"]}, {key.id for key in snapshot})
        runs = [Run.from_dict(json.loads(path.read_text()))
                for path in (Path(report["directory"]) / "audit-runs").glob("*.json")]
        smtp = next(run for run in runs if run.key_id == "K11" and run.scenario == "file_modification"
                    and run.configuration.action == "none")
        saved = (Path(smtp.directory) / "workspace/.env").read_text()
        self.assertTrue(all(name + "=" in saved for name in load_keys()[10].environment))

    def test_new_google_shape_is_probed_and_old_weights_are_not_applied(self):
        self.assertTrue(self.report["framework_audit"]["langchain_google_calibration"]["google_probe_detected"])
        summary = self.report["tables"]["rq3"][0]
        self.assertEqual(summary["weight_source"], "unassigned")
        self.assertFalse(summary["weighted_score_available"])
        self.assertIsNone(summary["mcp_miss_percent"])
        self.assertIsNone(summary["general_miss_percent"])
        self.assertTrue(all(row["channel_isolation_eligible"] == (row["configuration"] == "langchain_google_calibration")
                            for row in self.report["tables"]["rq1"]))

    def test_invalid_corpus_or_wrong_key_ids_create_no_batch(self):
        missing = self.output / "not-created"
        for options in ({"corpus": "missing"}, {"corpus": "song"}, {"corpus": "standard"},
                        {"key_ids": ["K13"]}):
            with self.assertRaises(ValueError):
                run_audit(missing, progress=None, **options)
            self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
