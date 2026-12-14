import base64
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import sync
from github_api import ApiError, GitHub, NoRedirect

MANAGER = "me/manager"
FORK = "me/example"
SOURCE = "alice/original"
OLD, NEW = "a" * 40, "b" * 40
PIN = dict(fork_id=1, owner_id=11, upstream=SOURCE, upstream_id=2,
           upstream_owner_id=22, branch="main")


def repo(name, number, **extra):
    return dict(full_name=name, id=number, owner={"id": number * 11},
                visibility="public", private=False, archived=False,
                disabled=False, default_branch="main", **extra)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.source = repo(SOURCE, 2)
        self.fork = repo(FORK, 1, fork=True, parent=repo(SOURCE, 2))
        self.api = Mock()
        self.api.forks.return_value = [FORK]
        self.api.repository.side_effect = {FORK: self.fork, SOURCE: self.source}.__getitem__
        self.api.head.side_effect = lambda name, branch: OLD if name == FORK else NEW
        self.api.compare.return_value = "ahead"
        self.config = dict(include=[], exclude=[], protected_branches=["custom", "test/acceptance"],
                           branches={})
        self.report = sync.Report()

    def execute(self, mode="sync", known=True, auto=False):
        return sync.run(self.api, MANAGER, self.config, {FORK: PIN} if known else {},
                        mode, self.report, auto)

    def test_fast_forward(self):
        self.assertFalse(self.execute())
        self.api.compare.assert_called_once_with(FORK, OLD, NEW)
        self.api.advance.assert_called_once_with(FORK, "main", NEW)

    def test_preview_never_updates_or_registers(self):
        self.assertFalse(self.execute("preview", False, True))
        self.assertFalse(self.execute("preview"))
        self.assertIn("可快进", self.report.render("preview"))
        self.api.advance.assert_not_called()

    def test_register_only_new(self):
        self.assertEqual(self.execute("register", False), {FORK: PIN})
        self.assertEqual(self.execute("register"), {})
        self.api.head.assert_not_called()
        self.api.advance.assert_not_called()

    def test_new_forks_wait_one_cycle(self):
        self.assertEqual(self.execute(known=False), {})
        self.assertEqual(self.execute(known=False, auto=True), {FORK: PIN})
        self.api.advance.assert_not_called()

    def test_fork_disappears(self):
        self.api.forks.return_value = []
        self.assertFalse(self.execute())
        self.api.repository.assert_not_called()
        self.api.advance.assert_not_called()

    def test_repository_changes_fail_closed(self):
        for target, key, value in [
            (self.source, "private", True), (self.source, "visibility", "internal"),
            (self.source, "archived", True), (self.source, "disabled", True),
            (self.source, "id", 99), (self.source["owner"], "id", 99),
            (self.fork, "id", 99), (self.fork, "fork", False),
            (self.fork, "parent", None), (self.fork, "private", True),
            (self.fork["parent"], "full_name", "bob/new"),
            (self.fork["parent"], "id", 99), (self.fork["owner"], "id", 99),
        ]:
            with self.subTest(key=key, value=value), patch.dict(target, {key: value}):
                self.assertEqual(self.execute(auto=True), {})
                self.api.advance.assert_not_called()

    def test_renamed_fork_not_registered_again(self):
        self.fork["full_name"] = "me/renamed"
        self.api.forks.return_value = ["me/renamed"]
        self.api.repository.side_effect = [self.fork, self.source]
        self.assertFalse(self.execute(auto=True))
        self.api.advance.assert_not_called()

    def test_missing_upstream_or_branch(self):
        self.api.repository.side_effect = [self.fork, ApiError(404), self.fork, self.source]
        self.execute()
        self.api.head.side_effect = ApiError(404)
        self.execute()
        self.assertFalse(self.report.failed)
        self.api.advance.assert_not_called()

    def test_never_reset_or_merge(self):
        for status in ("diverged", "behind", "unknown"):
            self.api.compare.return_value = status
            self.execute()
        self.api.head.side_effect = [NEW, NEW]
        self.execute()
        self.api.advance.assert_not_called()

    def test_concurrent_change(self):
        self.api.head.side_effect = [OLD, NEW, NEW, "c" * 40]
        self.execute()
        self.api.advance.assert_not_called()

    def test_last_minute_parent_change(self):
        self.api.repository.side_effect = [self.fork, self.source, dict(self.fork, fork=False)]
        self.execute()
        self.api.advance.assert_not_called()

    def test_branch_pin_and_protection(self):
        self.source["default_branch"] = "next"
        self.execute()
        self.api.advance.assert_called_once_with(FORK, "main", NEW)
        self.api.advance.reset_mock()
        self.config["branches"][FORK] = ["custom", "test/acceptance", "release/1", "release/1"]
        self.execute()
        self.api.advance.assert_called_once_with(FORK, "release/1", NEW)

    def test_scope(self):
        self.config["include"] = ["me/different"]
        self.execute()
        self.config.update(include=[FORK], exclude=[FORK])
        self.execute()
        self.api.repository.assert_not_called()

    def test_exclusion_precedes_all_modes_even_after_registration(self):
        self.config.update(include=[FORK], exclude=[FORK.upper()])
        for mode in ("preview", "register", "sync"):
            for known in (False, True):
                with self.subTest(mode=mode, known=known):
                    self.assertFalse(self.execute(mode, known, auto=True))
        self.api.repository.assert_not_called()
        self.api.advance.assert_not_called()

    def test_invalid_policy_stops_before_network(self):
        for branch in ("../main", "a//b", "x\n", "q?", "", "x.lock", "bad\\name"):
            self.config["branches"][FORK] = [branch]
            with self.assertRaises(ValueError):
                self.execute()
        self.api.forks.assert_not_called()

    def test_server_rejection_is_reported_and_next_branch_runs(self):
        self.config["branches"][FORK] = ["main", "next"]
        self.api.advance.side_effect = [ApiError(422), None]
        self.execute()
        self.assertTrue(self.report.failed)
        self.assertIn("422", self.report.render("sync"))
        self.assertEqual(self.api.advance.call_count, 2)

    def test_repository_files_validate(self):
        sync.validate(json.loads(Path("config.json").read_bytes()), json.loads(Path("forks.json").read_bytes()))

    def test_missing_token(self):
        env = {"MODE": "sync", "GITHUB_REPOSITORY": MANAGER, "GH_TOKEN": "read"}
        with patch.object(os, "environ", env), self.assertRaisesRegex(ValueError, "FORK_SYNC_TOKEN"):
            sync.main()


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.api = GitHub("read", "write")

    def test_pagination(self):
        regular = {"fork": False}
        self.api.request = Mock(side_effect=[[regular] * 100, [
            dict(fork=True, visibility="public", full_name=FORK),
            dict(fork=True, visibility="private", full_name="me/secret")]])
        self.assertEqual(list(self.api.forks("me")), [FORK])
        self.assertIn("&page=2", self.api.request.call_args.args[0])

    def test_write_404_does_not_hide_permission_problems(self):
        self.api.request = Mock(side_effect=ApiError(404))
        with self.assertRaises(ApiError) as result:
            self.api.advance(FORK, "main", NEW)
        report = sync.Report()
        report.error(FORK, SOURCE, "main", result.exception)
        self.assertTrue(report.failed)

    def test_full_cycle_with_simulated_responses(self):
        ref = lambda sha: {"ref": "refs/heads/main", "object": {"type": "commit", "sha": sha}}
        source = repo(SOURCE, 2)
        fork = repo(FORK, 1, fork=True, parent=source)
        self.api.request = Mock(side_effect=[
            [fork], fork, source, ref(OLD), ref(NEW), {"status": "ahead"},
            fork, source, ref(NEW), ref(OLD), ref(NEW),
        ])
        report = sync.Report()
        config = dict(include=[], exclude=[], protected_branches=[], branches={})
        sync.run(self.api, MANAGER, config, {FORK: PIN}, "sync", report)
        self.assertIn("已更新", report.render("sync"))
        writes = [c.args for c in self.api.request.call_args_list if len(c.args) > 1]
        self.assertEqual(writes, [("/repos/me/example/git/refs/heads/main", "PATCH",
                                   {"sha": NEW, "force": False})])

    def test_request_contract(self):
        request = Mock(return_value={"ref": "refs/heads/feature/1", "object": {"sha": NEW}})
        self.api.request = request
        self.api.advance(FORK, "feature/1", NEW)
        request.assert_called_once_with("/repos/me/example/git/refs/heads/feature/1", "PATCH",
                                        {"sha": NEW, "force": False})
        self.api.save(MANAGER, "main", b"{}\n", {FORK: PIN})
        path, method, body = request.call_args.args
        self.assertEqual((path, method), ("/repos/me/manager/contents/forks.json", "PUT"))
        self.assertEqual(json.loads(base64.b64decode(body["content"])), {FORK: PIN})
        self.assertEqual(body["sha"], "0967ef424bce6791893e9a57bb952f80fd536e93")

    def test_credential_separation(self):
        self.api.http = http = Mock()
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        http.open.return_value = response
        for method, token in [("GET", "read"), ("PUT", "read"), ("PATCH", "write"), ("POST", "write")]:
            self.api.request("/repos/me/example", method)
            self.assertEqual(http.open.call_args.args[0].get_header("Authorization"), "Bearer " + token)
        self.assertIsNone(NoRedirect().redirect_request())
