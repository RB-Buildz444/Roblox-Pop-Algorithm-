"""Exercise the workflow's real push against a local bare origin."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

PUBLISH = Path(__file__).resolve().parents[1] / "tools/publish-observations.sh"


class SnapshotPush(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {**os.environ, "DEFAULT_BRANCH": "main", "RUNNER_TEMP": str(self.root),
                    "GIT_AUTHOR_NAME": "Collector", "GIT_COMMITTER_NAME": "Collector",
                    "GIT_AUTHOR_EMAIL": "test@example.org", "GIT_COMMITTER_EMAIL": "test@example.org",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
        self.writer = self.root / "writer"
        self.bot = self.root / "bot"
        self.git(self.root, "init", "-b", "main", "writer")
        self.commit(self.writer, "daily.csv", "old")
        self.git(self.root, "clone", "--bare", "writer", "origin.git")
        self.url = (self.root / "origin.git").as_uri()
        self.git(self.root, "clone", "--depth=1", self.url, "bot")
        self.commit(self.bot, "daily.csv", "latest observations")

    def git(self, repo, *args):
        return subprocess.run(["git", *args], env=self.env, cwd=repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, repo, path, data):
        (repo / path).write_text(data)
        self.git(repo, "add", path)
        self.git(repo, "commit", "-m", "snapshot")

    def publish(self):
        return subprocess.run(["bash", str(PUBLISH)], cwd=self.bot, env=self.env,
                              capture_output=True, text=True, timeout=30)

    def test_normal_push(self):
        self.assertEqual(self.publish().returncode, 0)
        self.assertEqual(self.git(self.root / "origin.git", "show", "main:daily.csv"), "latest observations")

    def test_parallel_nonoverlapping_update(self):
        self.commit(self.writer, "other.txt", "separate update")
        self.git(self.writer, "push", self.url, "main")
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("attempt 2", result.stdout)
        origin = self.root / "origin.git"
        self.assertEqual(self.git(origin, "show", "main:other.txt"), "separate update")
        self.assertEqual(self.git(origin, "show", "main:daily.csv"), "latest observations")

    def test_conflicting_update_leaves_remote_untouched_and_snapshot_recoverable(self):
        self.commit(self.writer, "daily.csv", "concurrent observations")
        self.git(self.writer, "push", self.url, "main")
        result = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Conflicting changes", result.stdout)
        self.assertEqual(self.git(self.root / "origin.git", "show", "main:daily.csv"), "concurrent observations")
        self.assertEqual(self.git(self.bot, "status", "--porcelain"), "")
        self.assertEqual(self.git(self.bot, "show", "HEAD:daily.csv"), "latest observations")
        self.assertIn("+latest observations", (self.root / "observations.patch").read_text())
