import copy
import unittest
from unittest.mock import Mock, call

import sync
from github_api import ApiError, GitHub
from test_sync import FORK, MANAGER, NEW, OLD, PIN, SOURCE, repo


class BranchTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.forks.return_value = [FORK]
        self.fork = repo(FORK, 1, fork=True, parent=repo(SOURCE, 2))
        self.source = repo(SOURCE, 2)
        self.api.repository.side_effect = {FORK: self.fork, SOURCE: self.source}.__getitem__
        self.refs = {(FORK, "main"): OLD, (SOURCE, "main"): NEW}
        self.api.head.side_effect = self.head
        self.api.create.side_effect = self.create
        self.api.compare.return_value = "diverged"
        self.config = dict(include=[], exclude=[], protected_branches=[], branches={})
        self.pins = {FORK: copy.deepcopy(PIN)}

    def head(self, name, branch):
        if (name, branch) not in self.refs:
            raise ApiError(404)
        return self.refs[name, branch]

    def create(self, name, branch, sha):
        self.assertNotIn((name, branch), self.refs)
        self.refs[name, branch] = sha

    def execute(self, mode="sync"):
        self.report = sync.Report()
        return sync.run(self.api, MANAGER, self.config, self.pins, mode, self.report)

    def test_keep_v3_and_create_v4_then_fast_forward_only_v4(self):
        self.fork["default_branch"] = "v3"
        self.config.update(branches={FORK: ["v4", "v3"]}, protected_by_repo={FORK: ["v3"]})
        self.refs = {(FORK, "v3"): OLD, (SOURCE, "v4"): NEW}
        self.assertFalse(self.execute("preview"))
        self.api.create.assert_not_called()
        self.assertIn("将新建 v4", self.report.render("preview"))
        self.assertFalse(self.execute())
        self.api.create.assert_called_once_with(FORK, "v4", NEW)
        self.assertEqual(self.refs[FORK, "v3"], OLD)
        self.refs[SOURCE, "v4"] = "c" * 40
        self.api.compare.return_value = "ahead"
        self.execute()
        self.api.advance.assert_called_once_with(FORK, "v4", "c" * 40)
        self.assertNotIn(call(FORK, "v3"), self.api.head.call_args_list)

    def test_divergence_becomes_permanent_mirror_mapping(self):
        changes = self.execute()
        self.api.create.assert_called_once_with(FORK, "mirror/main", NEW)
        self.assertNotIn("mirrors", self.pins[FORK])
        self.assertEqual(changes[FORK], dict(PIN, mirrors=["main"]))
        self.pins.update(changes)
        self.assertFalse(self.execute())
        self.api.advance.assert_not_called()
        self.refs[SOURCE, "main"] = "c" * 40
        self.api.compare.return_value = "ahead"
        self.assertFalse(self.execute())
        self.api.advance.assert_called_once_with(FORK, "mirror/main", "c" * 40)
        self.assertEqual(self.refs[FORK, "main"], OLD)

    def test_preview_register_and_protections(self):
        self.assertFalse(self.execute("preview"))
        self.assertIn("mirror/main", self.report.render("preview"))
        self.assertFalse(self.execute("register"))
        for branch in ("main", "mirror/main"):
            self.config["protected_branches"] = [branch]
            self.assertFalse(self.execute())
        self.api.create.assert_not_called()
        self.api.advance.assert_not_called()

    def test_existing_unmanaged_mirror_never_adopted(self):
        for sha in (OLD, NEW):
            self.refs[FORK, "mirror/main"] = sha
            self.assertFalse(self.execute())
            self.assertIn("不接管", self.report.render("sync"))
        self.api.advance.assert_not_called()
        self.api.create.assert_not_called()

    def test_managed_mirror_missing_or_diverged_never_falls_back(self):
        self.pins[FORK]["mirrors"] = ["main"]
        self.execute()
        self.refs[FORK, "mirror/main"] = "d" * 40
        self.execute()
        self.api.advance.assert_not_called()
        self.api.create.assert_not_called()
        self.assertNotIn(call(FORK, "main"), self.api.head.call_args_list)

    def test_unavailable_source_or_ambiguous_history_never_creates(self):
        for status in ("behind", "unknown", "identical"):
            self.api.compare.return_value = status
            self.execute()
        self.api.compare.side_effect = ApiError(404)
        self.execute()
        self.refs.clear()
        self.execute()
        self.api.create.assert_not_called()
        self.api.advance.assert_not_called()

    def test_recheck_before_create(self):
        self.api.head.side_effect = [ApiError(404), NEW, NEW, OLD]
        self.execute()
        self.api.create.assert_not_called()
        self.api.head.side_effect = [OLD, NEW, ApiError(404), "c" * 40]
        self.assertFalse(self.execute())
        self.api.create.assert_not_called()

    def test_create_collision_never_registered_or_overwritten(self):
        self.api.create.side_effect = ApiError(422)
        self.assertFalse(self.execute())
        self.assertTrue(self.report.failed)
        self.api.advance.assert_not_called()

    def test_multiple_mirrors_preserve_other_registrations(self):
        self.config["branches"] = {FORK: ["main", "release/1"]}
        self.pins[FORK]["mirrors"] = ["other"]
        self.refs[FORK, "release/1"] = OLD
        self.refs[SOURCE, "release/1"] = NEW
        self.assertEqual(self.execute()[FORK]["mirrors"], ["main", "other", "release/1"])
        self.api.create.assert_called_with(FORK, "mirror/release/1", NEW)

    def test_reserved_namespace_never_updated_directly(self):
        self.config["branches"] = {FORK: ["mirror/main"]}
        self.execute()
        self.api.head.assert_not_called()

    def test_create_only_api(self):
        api = GitHub("read", "write")
        api.request = Mock(return_value={"ref": "refs/heads/mirror/main", "object": {"sha": NEW}})
        api.create(FORK, "mirror/main", NEW)
        api.request.assert_called_once_with(f"/repos/{FORK}/git/refs", "POST",
                                            {"ref": "refs/heads/mirror/main", "sha": NEW})
        api.request.side_effect = ApiError(403)
        with self.assertRaisesRegex(ApiError, "403"):
            api.create(FORK, "mirror/main", NEW)
