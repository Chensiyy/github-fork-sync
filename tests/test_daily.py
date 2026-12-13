import os
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

import daily
from github_api import ApiError

REPO = "me/manager"
TODAY = date(2026, 12, 13)
MORNING = "2026-12-13T00:17:33Z"


def history(*runs):
    return {"total_count": len(runs), "workflow_runs": list(runs)}


def run(number=7, event="schedule", updated=MORNING):
    return dict(id=number, event=event, updated_at=updated)


def jobs(status="success", finished=MORNING, name=daily.SYNC_STEP):
    step = dict(name=name, conclusion=status, completed_at=finished)
    return {"total_count": 1, "jobs": [{"conclusion": "success", "steps": [step]}]}


class DailyTest(unittest.TestCase):
    def decision(self, *responses):
        self.api = Mock()
        self.api.request.side_effect = responses
        return daily.check(self.api, REPO, TODAY)

    def test_missed_schedule(self):
        self.assertIs(self.decision(history())[0], True)

    def test_manual_and_scheduled_success_both_stop_sync(self):
        for event in ("schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                due, message = self.decision(history(run(event=event)), jobs())
                self.assertIs(due, False)
                self.assertIn("08:17:33", message)
                self.assertIn("me/manager/actions/runs/7", message)

    def test_preview_register_and_skipped_sync_do_not_count(self):
        due, _ = self.decision(history(run(), run(8), run(9)),
                               jobs(name="Preview or register forks"),
                               jobs("skipped", None),
                               {"total_count": 1, "jobs": [{"conclusion": "skipped"}]})
        self.assertIs(due, True)

    def test_failed_or_cancelled_attempt_can_retry(self):
        for status in ("failure", "cancelled", "timed_out"):
            self.assertIs(self.decision(history(run()), jobs(status))[0], True)

    def test_current_running_job_is_not_counted(self):
        current = {"total_count": 1, "jobs": [{"conclusion": None}]}
        self.assertIs(self.decision(history(run()), current)[0], True)

    def test_midnight_by_completion_time_not_dispatch_or_last_update(self):
        self.assertIs(self.decision(history(run()), jobs(finished="2026-12-12T15:59:59Z"))[0], True)
        self.assertIs(self.decision(history(run()), jobs(finished="2026-12-12T16:00:00Z"))[0], False)
        self.assertIs(self.decision(history(run(updated="2026-12-12T15:00:00Z")))[0], True)
        self.assertEqual(self.api.request.call_count, 1)

    def test_prior_attempt_and_later_no_op(self):
        previous = jobs()
        previous["jobs"].insert(0, jobs("skipped")["jobs"][0])
        previous["total_count"] = 2
        due, _ = self.decision(history(run(10), run()), jobs("skipped", None), previous)
        self.assertIs(due, False)
        self.assertIn("/runs/7/jobs?filter=all", self.api.request.call_args.args[0])

    def test_pagination(self):
        first = history(run(updated="2026-12-12T14:00:00Z"))
        first["total_count"] = 2
        due, _ = self.decision(first, history(run(8)), jobs())
        self.assertIs(due, False)
        self.assertIn("page=2", self.api.request.call_args_list[1].args[0])

    def test_incomplete_history_or_api_failure_blocks_writes(self):
        for responses in [(ApiError(403),), (history(run()), ApiError(500)),
                          ({"workflow_runs": [], "total_count": 1},),
                          (history(run()), {"total_count": 1, "jobs": [{"conclusion": "success"}]}),
                          (history(run()), jobs(finished=None)), ({},)]:
            self.assertIsNone(self.decision(*responses)[0])

    def test_output_is_explicit_and_closed_on_error(self):
        env = dict(GH_TOKEN="test", GITHUB_REPOSITORY=REPO,
                   GITHUB_OUTPUT="out", GITHUB_STEP_SUMMARY="summary")
        for due in (True, False, None):
            with patch.object(os, "environ", env), patch("daily.check", return_value=(due, "test")), \
                    patch("builtins.open", mock_open()) as files, patch("builtins.print"):
                self.assertEqual(daily.main(), int(due is None))
                if due is None:
                    self.assertEqual(files.call_count, 1)
                else:
                    files().write.assert_called_with(f"due={str(due).lower()}\n")

    def test_workflow_contract(self):
        workflow = Path(".github/workflows/sync.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count(f"- name: {daily.SYNC_STEP}\n"), 1)
        self.assertIn("if: steps.daily.outputs.due == 'true'", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
