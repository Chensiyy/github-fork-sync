import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import local_sync
from local_sync import git, update
from sync import Skip
from test_sync import FORK, PIN, SOURCE, repo


class LocalTest(unittest.TestCase):
    def setUp(self):
        self.env = {
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0",
        }
        for key, value in self.env.items():
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ[key])
            else:
                self.addCleanup(os.environ.pop, key)
            os.environ[key] = value
        base = Path(tempfile.gettempdir()) / "CodexWork"
        base.mkdir(exist_ok=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix="github-fork-sync-tests-", dir=base)))
        self.origin = root / "remote"
        self.work = root / "clone"
        git(root, "init", "-b", "main", str(self.origin))
        self.old = self.commit(self.origin, "base")
        git(root, "clone", str(self.origin), str(self.work))
        self.new = self.commit(self.origin, "next")
        self.api = Mock()
        self.api.repository.side_effect = {
            FORK: repo(FORK, 1, fork=True, parent=repo(SOURCE, 2)), SOURCE: repo(SOURCE, 2)
        }.__getitem__
        self.api.head.return_value = self.new
        self.config = dict(include=[], exclude=[], protected_branches=["custom"], branches={})

        # Keep all Git traffic local, substituting only the URL seen by the identity check.
        def run(path, *args):
            if args == ("remote", "get-url", "origin"):
                return "git@github.com:me/example.git"
            return git(path, *args)

        self.enterContext(patch.object(local_sync, "git", run))

    def commit(self, path, content):
        (path / "file.txt").write_text(content, encoding="utf-8")
        git(path, "add", "file.txt")
        git(path, "-c", "user.name=Test", "-c", "user.email=test@example.org",
            "commit", "-m", content)
        return git(path, "rev-parse", "HEAD")

    def test_preview_then_fast_forward(self):
        self.assertIn("未改动", update(self.work, self.api, self.config, {FORK: PIN}))
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), self.old)
        self.assertIn("已更新", update(self.work, self.api, self.config, {FORK: PIN}, True))
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), self.new)
        self.assertEqual((self.work / "file.txt").read_text(), "next")

    def test_diverged(self):
        personal = self.commit(self.work, "local")
        with self.assertRaisesRegex(Skip, "分歧"):
            update(self.work, self.api, self.config, {FORK: PIN}, True)
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), personal)

    def test_follow_only_registered_mirror(self):
        pin = dict(PIN, mirrors=["main"])
        with self.assertRaisesRegex(Skip, "分支"):
            update(self.work, self.api, self.config, {FORK: pin}, True)
        self.api.repository.assert_not_called()
        git(self.work, "switch", "-c", "mirror/main")
        with self.assertRaisesRegex(Skip, "分支"):
            update(self.work, self.api, self.config, {FORK: PIN}, True)
        update(self.work, self.api, self.config, {FORK: pin})
        self.api.head.assert_called_once_with(FORK, "mirror/main")

    def test_repository_protection_even_when_selected(self):
        self.config["protected_by_repo"] = {FORK: ["main"]}
        with self.assertRaisesRegex(Skip, "分支"):
            update(self.work, self.api, self.config, {FORK: PIN}, True)
        self.api.repository.assert_not_called()

    def test_protected_and_dirty(self):
        git(self.work, "switch", "-c", "custom")
        with self.assertRaisesRegex(Skip, "分支"):
            update(self.work, self.api, self.config, {FORK: PIN}, True)
        (self.work / "file.txt").write_text("mine", encoding="utf-8")
        with self.assertRaisesRegex(Skip, "工作区"):
            update(self.work, self.api, self.config, {FORK: PIN}, True)
        self.api.repository.assert_not_called()
        self.assertEqual((self.work / "file.txt").read_text(), "mine")
