"""Keep tool evidence visible in the browser workbench."""

from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest

from secret_filter.experiments.samples import run_cases
from secret_filter.fixtures import CALIBRATION_VALUE
from secret_filter.harness.filters import REDACTION_PLACEHOLDER
from secret_filter.workbench.observation import ObservationCollector


class WorkbenchTests(unittest.TestCase):
    def test_command_panels_join_real_output_to_captured_requests(self):
        """W01: Compare real file-read output with captured none/block/redact requests."""
        collector = ObservationCollector()
        collector.active = "terminal-evidence"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            collector.install(stack)
            report = run_cases(Path(directory), experiment_type=2)
        self.assertTrue(report.passed)
        runs = collector.tool_runs("terminal-evidence")
        self.assertEqual(len(runs), 3)
        self.assertEqual([run.outputs[1].status for run in runs],
                         ["unchanged", "blocked", "redacted"])
        for run in runs:
            self.assertEqual([output.arguments["path"] for output in run.outputs],
                             ["config.py", ".env"])
            self.assertIn(CALIBRATION_VALUE, run.outputs[1].before)
        self.assertEqual(runs[0].outputs[1].before, runs[0].outputs[1].after)
        self.assertIsNone(runs[1].outputs[1].after)
        self.assertEqual(runs[2].outputs[1].after,
                         runs[2].outputs[1].before.replace(CALIBRATION_VALUE, REDACTION_PLACEHOLDER))


if __name__ == "__main__":
    unittest.main()
