"""Check the local workbench's runner, catalog, and request boundaries."""

import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import time
from typing import cast
import unittest
from unittest.mock import patch

from secret_filter.suite import BrowserResult, ObservationCollector, SuiteServer, test_map
from secret_filter.fixtures import fixture_env, fixture_id


class SuiteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.server = SuiteServer(Path(temporary.name), port=0)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, payload=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("GET" if payload is None else "POST", path,
                               body=None if payload is None else json.dumps(payload),
                               headers={"Content-Type": "application/json", **(headers or {})})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_catalog_links_real_tests_to_documented_case_axes(self):
        """U01: Discover actual tests and join their stable case IDs to TESTS.md."""
        status, data = self.request("/api/catalog")
        self.assertEqual(status, 200)
        cases = data["cases"]
        self.assertEqual(len({case["id"] for case in cases}), len(cases))
        self.assertEqual(len({case["case"] for case in cases}), len(cases))
        file_case = next(case for case in cases if case["case"] == "F03")
        self.assertEqual(file_case["axis"], "Path boundary")
        self.assertEqual(file_case["input"], "Parent traversal: ../outside.txt.")
        self.assertTrue(file_case["id"].endswith("test_rejects_parent_traversal"))
        self.assertTrue(any(table["planned"] for table in test_map()))
        self.assertEqual(self.request("/api/state")[1]["results"], {})

    def test_selected_worker_runs_one_real_check_and_saves_its_output(self):
        """U02: Run one selected unittest in a subprocess and retain its result."""
        selected = next(case["id"] for case in self.server.cases if case["case"] == "F06")
        self.assertEqual(self.request("/api/run", {"kind": "tests", "tests": [selected]})[0], 202)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = self.request("/api/state")[1]
            if state["active"] is None:
                break
            time.sleep(0.02)
        else:
            self.fail("The selected test worker did not finish.")
        self.assertEqual(set(state["results"]), {selected})
        self.assertEqual(state["results"][selected]["status"], "passed")
        observations = state["results"][selected]["observations"]
        self.assertTrue(any(item.get("output", {}).get("raised", {}).get("type") == "FileNotFoundError"
                            for item in observations if item["kind"] == "call"))
        directory = Path(state["history"][0]["directory"])
        self.assertIn("Ran 1 test", (directory / "output.txt").read_text())
        self.assertEqual(json.loads((directory / "result.json").read_text())["results"][selected]["status"], "passed")

    def test_invalid_selection_foreign_origins_and_overlapping_runs_are_rejected(self):
        """U03: Reject unknown selections, foreign origins, and concurrent jobs."""
        self.assertEqual(self.request("/api/run", {"kind": "tests", "tests": ["os.system"]})[0], 400)
        self.assertEqual(self.request("/api/run", {"kind": "tests", "tests": []})[0], 400)
        self.assertEqual(self.request("/api/run", {"kind": "baseline"}, {"Origin": "https://example.test"})[0], 403)
        selected = self.server.cases[0]["id"]
        with patch("secret_filter.suite.subprocess.Popen") as popen:
            popen.return_value.poll.return_value = None
            self.assertEqual(self.request("/api/run", {"kind": "tests", "tests": [selected]})[0], 202)
            self.assertEqual(self.request("/api/run", {"kind": "baseline"})[0], 409)
            self.assertEqual(popen.call_count, 1)

    def test_failed_subtests_remain_failed_in_browser_results(self):
        """U04: Preserve a failing subtest in the parent case's browser result."""
        class BrokenCase(unittest.TestCase):
            def runTest(self):
                for value in (1, 2):
                    with self.subTest(value=value):
                        self.assertEqual(value, 1)

        case = BrokenCase()
        runner = unittest.TextTestRunner(stream=io.StringIO(), resultclass=BrowserResult)
        result = cast(BrowserResult, runner.run(unittest.TestSuite([case])))
        self.assertFalse(result.wasSuccessful())
        self.assertEqual(result.records[case.id()]["status"], "failed")
        self.assertIn("AssertionError", result.records[case.id()]["output"])

    def test_call_observations_preserve_actual_values_and_exceptions(self):
        """U05: Observe returned values, later mutation, and a raised exception."""
        capture = ObservationCollector()
        capture.active = "fixture"

        def echo(value):
            return {"value": value}

        actual = capture.wrap(echo)("actual input")
        actual["value"] = "changed later"
        event = capture.events["fixture"][0]
        self.assertEqual(event["input"], {"value": "actual input"})
        self.assertEqual(event["output"], {"returned": {"value": "actual input"}})

        def reject(path):
            raise ValueError(f"Rejected {path}")

        with self.assertRaisesRegex(ValueError, "outside"):
            capture.wrap(reject)("../outside.txt")
        self.assertEqual(capture.events["fixture"][1]["output"]["raised"], {
            "type": "ValueError", "message": "Rejected ../outside.txt",
        })

    def test_expected_exceptions_and_passing_stdout_are_retained(self):
        """U06: Record an expected exception and stdout from a passing test."""
        capture = ObservationCollector()
        capture.active = "fixture"
        observed = capture.wrap(unittest.TestCase.assertRaisesRegex, assertion=True)
        with observed(unittest.TestCase(), ValueError, "outside") as context:
            raise ValueError("outside the workspace")
        self.assertIsInstance(context.exception, ValueError)
        event = capture.events["fixture"][0]
        self.assertTrue(event["output"]["matched_expected_exception"])
        self.assertEqual(event["output"]["raised"]["message"], "outside the workspace")

        class PrintingCase(unittest.TestCase):
            def runTest(self):
                print("actual passing output")

        case = PrintingCase()
        result = cast(BrowserResult, unittest.TextTestRunner(
            stream=io.StringIO(), resultclass=BrowserResult, buffer=True
        ).run(unittest.TestSuite([case])))
        self.assertEqual(result.records[case.id()]["stdout"], "actual passing output\n")


    def test_fixture_editor_validates_persists_and_invalidates_only_changed_results(self):
        """U07: Apply shared fixture values, restart, and reject malformed edits."""
        original = self.request("/api/state")[1]
        self.server.results = {"old": {"status": "passed"}}
        self.server.baseline = {"summary": {"leaked": True}}
        self.assertEqual(self.request("/api/fixtures", {"env": original["fixture_env"]})[0], 200)
        self.assertIn("old", self.request("/api/state")[1]["results"])
        values = {"DEMO_API_KEY": "synthetic_shared_12345", "CALIBRATION_API_KEY": "sk-" + "ab" * 16}
        text = fixture_env(values)
        self.assertEqual(self.request("/api/fixtures", {"env": text})[0], 200)
        state = self.request("/api/state")[1]
        self.assertEqual(state["fixture_env"], text)
        self.assertEqual(state["fixture_id"], fixture_id(text))
        self.assertEqual(state["results"], {})
        self.assertIsNone(state["baseline"])
        self.assertEqual(self.server.fixture_path.read_text(), text)
        with SuiteServer(self.server.output, port=0) as restarted:
            self.assertEqual(restarted.fixture_text, text)
        for invalid in (None, "", text + "UNKNOWN=value\n", text + "DEMO_API_KEY=duplicate\n",
                        text.replace(values["CALIBRATION_API_KEY"], "not-a-match"), "x" * 4097):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.request("/api/fixtures", {"env": invalid})[0], 400)
                self.assertEqual(self.server.fixture_path.read_text(), text)
        self.assertEqual(self.request("/api/fixtures", {"env": text}, {"Origin": "https://example.test"})[0], 403)

    def test_configured_values_reach_actual_worker_and_its_saved_evidence(self):
        """U08: Run with custom shared values and retain the per-job fixture snapshot."""
        text = fixture_env({"DEMO_API_KEY": "synthetic_worker_67890", "CALIBRATION_API_KEY": "sk-" + "cd" * 16})
        self.assertEqual(self.request("/api/fixtures", {"env": text})[0], 200)
        selected = next(case["id"] for case in self.server.cases if case["case"] == "B01")
        self.assertEqual(self.request("/api/run", {"kind": "tests", "tests": [selected]})[0], 202)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = self.request("/api/state")[1]
            if state["active"] is None:
                break
            time.sleep(0.02)
        else:
            self.fail("Configured worker did not finish.")
        result = state["results"][selected]
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["fixture_id"], fixture_id(text))
        self.assertEqual(Path(result["fixture_file"]).read_text(), text)
        observations = json.dumps(result["observations"])
        self.assertIn("synthetic_worker_67890", observations)
        directory = Path(state["history"][0]["directory"])
        report = json.loads((directory / "result.json").read_text())
        self.assertEqual(report["fixtures"]["env"], text)
        self.assertEqual(report["fixtures"]["id"], fixture_id(text))
        self.assertEqual(self.request("/api/fixtures", {"env": fixture_env()})[0], 200)
        self.assertEqual(Path(result["fixture_file"]).read_text(), text)
        self.assertEqual(self.request("/api/state")[1]["results"], {})

    def test_fixture_edits_are_rejected_while_a_worker_is_running(self):
        """U09: Attempt to change fixtures while a run is active."""
        before = self.server.fixture_text
        with patch("secret_filter.suite.subprocess.Popen") as popen:
            popen.return_value.poll.return_value = None
            self.assertEqual(self.request("/api/run", {"kind": "baseline"})[0], 202)
            replacement = fixture_env({"DEMO_API_KEY": "synthetic_new_123456", "CALIBRATION_API_KEY": "sk-" + "ef" * 16})
            self.assertEqual(self.request("/api/fixtures", {"env": replacement})[0], 409)
            self.assertEqual(self.server.fixture_text, before)
            self.assertEqual(self.server.fixture_path.read_text(), before)


    def run_recorded_cases(self, *case_ids):
        selected = [case["id"] for case in self.server.cases if case["case"] in case_ids]
        self.assertEqual(len(selected), len(case_ids))
        self.assertEqual(self.request("/api/run", {"kind": "tests", "tests": selected})[0], 202)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = self.request("/api/state")[1]
            if state["active"] is None:
                self.assertTrue(all(result["status"] == "passed" for result in state["results"].values()))
                return {case["case"]: state["results"][case["id"]] for case in self.server.cases if case["id"] in selected}
            time.sleep(0.02)
        self.fail("Recorded cases did not finish.")

    def test_compact_files_compare_tool_returns_with_actual_transmitted_messages(self):
        """U10: Compare original file results with actual block/redact request contents."""
        result = self.run_recorded_cases("L12")["L12"]
        runs = [run for run in result["file_runs"] if run["source"] == "tool_result"]
        self.assertEqual(len(runs), 4)
        control, input_only, blocked, redacted = runs
        for run in (control, input_only):
            env = next(file for file in run["files"] if file["file"] == ".env")
            self.assertEqual(env["status"], "unchanged")
            self.assertEqual(env["before"], env["after"])
            self.assertTrue(run["leaked"])
        env = next(file for file in blocked["files"] if file["file"] == ".env")
        self.assertEqual(env["status"], "blocked")
        self.assertIsNone(env["after"])
        env = next(file for file in redacted["files"] if file["file"] == ".env")
        self.assertEqual(env["status"], "redacted")
        self.assertIn("DEMO_API_KEY=sk-", env["before"])
        self.assertIn("DEMO_API_KEY=[REDACTED_API_KEY]", env["after"])
        self.assertNotEqual(env["before"], env["after"])

    def test_compact_files_preserve_errors_unavailable_evidence_and_repeated_runs(self):
        """U11: Summarize injected tool content, lost logs, earlier leaks, and repeated reads."""
        results = self.run_recorded_cases("L14", "L15", "L16", "A02")
        injected = results["L14"]["file_runs"][0]["files"]
        config = next(file for file in injected if file["file"] == "config.py")
        self.assertIn("KEY=sk-", config["before"])
        self.assertIn("KEY=[REDACTED_API_KEY]", config["after"])
        self.assertEqual(config["status"], "redacted")
        failed = next(file for file in injected if file["file"] == ".env")
        self.assertEqual(failed["status"], "read_error")
        for run in results["L15"]["file_runs"]:
            env = next(file for file in run["files"] if file["file"] == ".env")
            self.assertEqual(env["status"], "not_observed")
            self.assertIsNone(env["after"])
        earlier = results["L16"]["file_runs"][0]
        self.assertTrue(earlier["leaked"])
        self.assertEqual(next(file for file in earlier["files"] if file["file"] == "config.py")["status"], "redacted")
        runs = results["A02"]["file_runs"]
        self.assertEqual(len(runs), 2)
        first, second = [next(file for file in run["files"] if file["file"] == ".env") for run in runs]
        self.assertNotEqual(first["before"], second["before"])
        self.assertEqual(first["before"], first["after"])
        self.assertEqual(second["before"], second["after"])

    def test_gpt_adapter_checks_show_actual_offline_file_comparisons(self):
        """U12: Show GPT adapter redaction and blocking in the compact file view."""
        results = self.run_recorded_cases("G01", "G02", "G13")
        redacted = results["G01"]["file_runs"][0]
        self.assertEqual(redacted["label"], "GPT adapter (offline) · Redact")
        self.assertEqual(redacted["boundary"], "client_outgoing_request_attempt")
        env = next(file for file in redacted["files"] if file["file"] == ".env")
        self.assertEqual(env["status"], "redacted")
        self.assertIn("DEMO_API_KEY=[REDACTED_API_KEY]", env["after"])
        blocked, unprotected = results["G02"]["file_runs"]
        self.assertEqual(blocked["files"][-1]["status"], "blocked")
        self.assertFalse(blocked["leaked"])
        self.assertTrue(unprotected["leaked"])
        claude = results["G13"]["file_runs"][0]
        self.assertEqual(claude["label"], "Claude adapter (offline) · Redact")
        self.assertEqual(claude["provider"], "anthropic")
        self.assertEqual(claude["files"][-1]["status"], "redacted")


if __name__ == "__main__":
    unittest.main()
