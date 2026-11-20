"""Exercise real Git commits and pushes against a local bare remote."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from secret_filter.workbench.publish import PublicationError, publish_saved_run, repository_url
from secret_filter.workbench.run_log import RUN_LOG_HEADER


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.remote = self.root / "remote.git"
        self.repo = self.root / "source"
        self.git(self.root, "init", "--bare", "--initial-branch=main", str(self.remote))
        self.git(self.root, "init", "--initial-branch=main", str(self.repo))
        self.git(self.repo, "config", "user.name", "Run publisher test")
        self.git(self.repo, "config", "user.email", "publisher@example.invalid")
        self.git(self.repo, "remote", "add", "origin", str(self.remote))
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "RUNS.md").write_text(RUN_LOG_HEADER)
        (self.repo / "README.md").write_text("Original code and documentation\n")
        self.git(self.repo, "add", "docs/RUNS.md", "README.md")
        self.git(self.repo, "commit", "-m", "Initial repository")
        self.git(self.repo, "push", "-u", "origin", "main")
        self.git(self.repo, "switch", "-c", "development")

    def git(self, directory, *arguments):
        return subprocess.run(["git", "-C", str(directory), *arguments], check=True,
                              capture_output=True, text=True).stdout.strip()

    def archived_run(self, name="audit-example", notes="Saved notes"):
        directory = self.repo / "results" / name
        directory.mkdir(parents=True)
        (directory / "responses.jsonl").write_bytes(b'{"status":200,"body":"actual wire evidence"}\n')
        (directory / "fixture.bin").write_bytes(b"\x00\xff\x01binary evidence")
        (directory / ".env").write_text("SYNTHETIC_KEY=fixture\n")
        (self.repo / "results" / (name + "-results.csv")).write_bytes(b"run_id,result\r\nexample,completed\r\n")
        with (self.repo / "docs" / "RUNS.md").open("a") as stream:
            stream.write(f"| 2026-11-19 | `{name}` | `results/{name}-results.csv` | RQ1 | TrueFoundry | Experiment | K01 | Off | {notes} |\n")
        return directory

    def remote_bytes(self, path):
        return subprocess.run(["git", "-C", str(self.remote), "show", "main:" + path],
                              check=True, capture_output=True).stdout

    def test_publishes_every_file_to_default_branch_without_touching_source_edits(self):
        directory = self.archived_run()
        (self.repo / "README.md").write_text("Unrelated staged code edit\n")
        self.git(self.repo, "add", "README.md")
        before = {"head": self.git(self.repo, "rev-parse", "HEAD"),
                  "status": self.git(self.repo, "status", "--porcelain"),
                  "index": self.git(self.repo, "diff", "--cached")}
        published = publish_saved_run(self.repo, directory.name)
        self.assertTrue(published["published"])
        self.assertEqual(published["branch"], "main")
        self.assertEqual(published["commit"], self.git(self.remote, "rev-parse", "main"))
        self.assertIn(b"Saved notes", self.remote_bytes("docs/RUNS.md"))
        for path in directory.rglob("*"):
            if path.is_file():
                self.assertEqual(self.remote_bytes(str(path.relative_to(self.repo))), path.read_bytes())
        csv = self.repo / "results" / (directory.name + "-results.csv")
        self.assertEqual(self.remote_bytes(str(csv.relative_to(self.repo))), csv.read_bytes())
        self.assertEqual(self.remote_bytes("README.md"), b"Original code and documentation\n")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), before["head"])
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), before["status"])
        self.assertEqual(self.git(self.repo, "diff", "--cached"), before["index"])
        self.assertEqual(publish_saved_run(self.repo, directory.name)["commit"], published["commit"])
        self.assertEqual(self.remote_bytes("docs/RUNS.md").count(b"`audit-example`"), 1)

    def test_rejected_push_is_retryable_without_losing_evidence(self):
        directory = self.archived_run()
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        before = self.git(self.remote, "rev-parse", "main")
        with self.assertRaisesRegex(PublicationError, "rejected"):
            publish_saved_run(self.repo, directory.name)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)
        self.assertTrue((directory / "fixture.bin").is_file())
        hook.unlink()
        self.assertTrue(publish_saved_run(self.repo, directory.name)["published"])

    def test_concurrent_remote_commit_is_preserved_when_push_retries(self):
        self.archived_run("audit-first", "First run")
        self.archived_run("audit-second", "Second run")
        import secret_filter.workbench.publish as publishing
        original_git = publishing.git
        concurrent = False

        def race(directory, *arguments, **kwargs):
            nonlocal concurrent
            if arguments[0] == "push" and not concurrent:
                concurrent = True
                publishing._publish_saved_run(self.repo, "audit-second")
            return original_git(directory, *arguments, **kwargs)

        with patch.object(publishing, "git", side_effect=race):
            self.assertTrue(publish_saved_run(self.repo, "audit-first")["published"])
        log = self.remote_bytes("docs/RUNS.md")
        self.assertEqual(log.count(b"`audit-first`"), 1)
        self.assertEqual(log.count(b"`audit-second`"), 1)
        self.assertEqual(self.remote_bytes("results/audit-second/.env"), b"SYNTHETIC_KEY=fixture\n")

    def test_existing_remote_evidence_is_not_overwritten(self):
        directory = self.archived_run()
        publish_saved_run(self.repo, directory.name)
        before = self.git(self.remote, "rev-parse", "main")
        (directory / "fixture.bin").write_bytes(b"Changed evidence")
        with self.assertRaisesRegex(PublicationError, "different evidence"):
            publish_saved_run(self.repo, directory.name)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)

    def test_github_links_do_not_include_authentication(self):
        self.assertEqual(repository_url("git@github.com:Mighty303/secret-filter-eval.git"),
                         "https://github.com/Mighty303/secret-filter-eval")
        self.assertEqual(repository_url("https://token@github.com/Mighty303/secret-filter-eval.git"),
                         "https://github.com/Mighty303/secret-filter-eval")


if __name__ == "__main__":
    unittest.main()
