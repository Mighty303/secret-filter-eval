"""Verify the campaign table against multiple real batches and archived evidence."""

import csv
import json
from pathlib import Path
import tempfile
import unittest

from secret_filter.cli import build_parser
from secret_filter.experiments.benchmark import collect_batches, run_benchmark
from secret_filter.experiments.samples import run_cases
from secret_filter.records import AuditRun, BenchmarkReport


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name).resolve()
        cls.batches = [Path(run_cases(cls.root / "sources", experiment_type=kind).comparison_path).parent
                       for kind in (1, 2, 2)]

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix="benchmark-", dir=self.root))

    def rows(self, path):
        with Path(path).open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))

    def test_combined_table_preserves_results_and_archives_all_evidence(self):
        """B01: Combine real prompt and file batches with one root result table."""
        report = collect_batches(self.directory, self.batches[:2])
        rows = self.rows(report.result_csv_path)
        self.assertEqual(len(rows), 42)
        self.assertEqual(len(report.run_ids), 6)
        self.assertEqual(len(report.sources), 2)
        self.assertEqual({row["campaign_id"] for row in rows}, {self.directory.name})
        self.assertEqual(report.scenarios, ["calibration_tool_result", "calibration_user_input"])
        self.assertTrue(report.calibration_only)
        expected = {(row["run_id"], row["channel"]): row
                    for batch in self.batches[:2] for row in self.rows(batch / "result.csv")}
        for row in rows:
            original = expected[row["run_id"], row["channel"]]
            for field in ("result", "experiment_id", "baseline_run_id", "action", "boundary", "batch_id"):
                self.assertEqual(row[field], original[field])
            record = AuditRun.from_dict(json.loads(Path(row["run_record_path"]).read_text()))
            for path in (row["summary_path"], record.summary.request_log,
                         record.summary.response_log, record.summary.workspace):
                self.assertTrue(Path(path).is_relative_to(self.directory))
                self.assertTrue(Path(path).exists())
            # The original files are archived even if the source batch is later removed.
            self.assertEqual(Path(record.summary.request_log).read_bytes(),
                             Path(original["summary_path"]).with_name("requests.jsonl").read_bytes())
            self.assertTrue((Path(record.summary.workspace) / ".env").exists())
        saved = BenchmarkReport.from_dict(json.loads((self.directory / "campaign.json").read_text()))
        self.assertEqual(saved.to_dict(), report.to_dict())

    def test_append_is_idempotent_and_repetitions_keep_their_own_baselines(self):
        """B02: Extend one campaign without duplicates or cross-batch baseline pairing."""
        first = collect_batches(self.directory, [self.batches[1]])
        before = Path(first.result_csv_path).read_bytes()
        again = collect_batches(self.directory, [self.batches[1], self.batches[1]])
        self.assertEqual(Path(again.result_csv_path).read_bytes(), before)
        report = collect_batches(self.directory, [self.batches[2]])
        rows = self.rows(report.result_csv_path)
        self.assertEqual(len(rows), 42)
        self.assertEqual(len(report.run_ids), 6)
        self.assertEqual({row["experiment_id"] for row in rows}, {"CAL-FILE"})
        for batch in self.batches[1:]:
            group = [row for row in rows if row["batch_id"] == batch.name]
            baseline = next(row["run_id"] for row in group if row["action"] == "none")
            self.assertEqual({row["baseline_run_id"] for row in group}, {baseline})
        self.assertTrue(set(first.run_ids).issubset(report.run_ids))

    def test_invalid_source_does_not_replace_the_campaign(self):
        """B03: Reject incomplete or inconsistent sources before changing the master table."""
        report = collect_batches(self.directory, [self.batches[0]])
        before_csv = Path(report.result_csv_path).read_bytes()
        before_manifest = (self.directory / "campaign.json").read_bytes()
        bad = Path(run_cases(self.root / "bad", experiment_type=2).comparison_path).parent
        path = bad / "result.csv"
        rows = self.rows(path)
        columns = list(rows[0])
        for changed in (rows[:-1], [{**row, "result": "redacted"} if i == 0 else row
                                  for i, row in enumerate(rows)]):
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                writer.writerows(changed)
            with self.assertRaises(ValueError):
                collect_batches(self.directory, [bad])
            self.assertEqual(Path(report.result_csv_path).read_bytes(), before_csv)
            self.assertEqual((self.directory / "campaign.json").read_bytes(), before_manifest)
            self.assertFalse((self.directory / "logs" / bad.name).exists())

    def test_default_command_collects_the_supported_matrix_in_one_campaign(self):
        """B04: The benchmark entry point produces the complete supported calibration table."""
        report = run_benchmark(self.root)
        self.assertEqual(len(self.rows(report.result_csv_path)), 63)
        self.assertEqual(len(report.run_ids), 9)
        self.assertEqual(len(report.sources), 1)
        self.assertEqual(len(report.scenarios), 3)
        self.assertEqual(report.failed_run_ids, [])
        args = build_parser().parse_args(["benchmark", "--batch", str(self.batches[0]),
                                         "--batch", str(self.batches[1]), "--campaign", report.campaign_path])
        self.assertEqual(args.batch, self.batches[:2])
        self.assertEqual(args.campaign, Path(report.campaign_path))
        self.assertFalse(args.no_container)

    def test_changed_source_is_rejected_and_debug_history_is_not_discovered(self):
        """B05: Only explicit sources are included; changed inputs cannot silently replace them."""
        source = Path(run_cases(self.root / "changed", experiment_type=1).comparison_path).parent
        report = collect_batches(self.directory, [source])
        before = Path(report.result_csv_path).read_bytes()
        path = source / "result.csv"
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            collect_batches(self.directory, [source])
        self.assertEqual(Path(report.result_csv_path).read_bytes(), before)
        self.assertEqual(len(report.sources), 1)
        self.assertEqual(len(report.run_ids), 3)
        with self.assertRaises(ValueError):
            collect_batches(self.directory, [self.directory])


if __name__ == "__main__":
    unittest.main()
