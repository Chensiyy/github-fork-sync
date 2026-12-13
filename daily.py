"""Decide whether the serialized Fork sync workflow should run its write step."""

import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from github_api import ApiError, GitHub

BEIJING = timezone(timedelta(hours=8))
SYNC_STEP = "Sync registered forks"


def pages(api, path, key, **params):
    """Never interpret an incomplete history as permission to sync."""
    seen = 0
    page = 1
    while True:
        query = urlencode({**params, "per_page": 100, "page": page})
        data = api.request(f"{path}?{query}")
        rows = data[key]
        yield from rows
        seen += len(rows)
        if seen >= data["total_count"]:
            return
        if not rows or (key == "workflow_runs" and seen >= 1000):
            raise ApiError("Actions 历史不完整")
        page += 1


def local_time(timestamp):
    value = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("时间戳缺少时区")
    return value.astimezone(BEIJING)


def last_success(api, repo, today):
    # Re-running a workflow keeps its original creation date and run ID for up
    # to 30 days. Inspect all attempts of runs updated today, including our own.
    root = f"/repos/{repo}/actions"
    runs = pages(api, f"{root}/workflows/sync.yml/runs", "workflow_runs",
                 created=f">={today - timedelta(days=31)}")
    for run in runs:
        if run["event"] not in ("schedule", "workflow_dispatch"):
            continue
        if local_time(run["updated_at"]).date() < today:
            continue
        jobs = pages(api, f"{root}/runs/{run['id']}/jobs", "jobs", filter="all")
        for job in jobs:
            if job["conclusion"] in (None, "skipped"):
                continue
            if job["conclusion"] == "success" and not job.get("steps"):
                raise ApiError("成功任务缺少步骤记录")
            for step in job.get("steps") or []:
                if step["name"] != SYNC_STEP or step["conclusion"] != "success":
                    continue
                finished = local_time(step["completed_at"])
                if finished.date() == today:
                    return run["id"], finished
    return None


def check(api, repo, today):
    try:
        previous = last_success(api, repo, today)
    except (ApiError, KeyError, ValueError, TypeError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, ApiError) else "Actions 返回的数据不完整"
        return None, f"无法确认今天是否已同步（{reason}）。本轮停止，后续触发时重新检查。"
    if previous:
        run_id, finished = previous
        url = f"https://github.com/{repo}/actions/runs/{run_id}"
        return False, (f"北京时间 {finished:%Y-%m-%d %H:%M:%S} [已成功同步]({url})。"
                       "本轮跳过，不再扫描或更新 Fork。")
    return True, f"北京时间 {today} 尚无成功同步记录，本轮尝试同步。"


def main():
    api = GitHub(os.environ["GH_TOKEN"])
    due, message = check(api, os.environ["GITHUB_REPOSITORY"], datetime.now(BEIJING).date())
    print(message)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"## 每日同步检查\n\n{message}\n\n")
    if due is None:
        return 1
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"due={str(due).lower()}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
