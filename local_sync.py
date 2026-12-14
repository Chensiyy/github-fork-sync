"""Opt-in helper for explicitly named local clones. No pushes or branch switches."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from github_api import ApiError, GitHub
from sync import Skip, identify, protected, selected, validate


def git(path, *args):
    result = subprocess.run(["git", "-C", str(path), *args], capture_output=True,
                            encoding="utf-8", errors="replace", check=True)
    return result.stdout.strip()


def checkout(path):
    if not (path / ".git").exists():
        raise Skip("请指定仓库或工作树的根目录")
    origin = git(path, "remote", "get-url", "origin")
    match = re.fullmatch(r"(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)"
                         r"([\w-]+/[\w.-]+?)(?:\.git)?/?", origin, re.ASCII)
    if not match:
        raise Skip("无法识别 origin")
    if git(path, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"):
        raise Skip("工作区有改动")
    branch = git(path, "branch", "--show-current")
    if not branch:
        raise Skip("当前未检出分支")
    for marker in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD",
                   "REVERT_HEAD", "sequencer", "BISECT_START"):
        if (path / git(path, "rev-parse", "--git-path", marker)).exists():
            raise Skip("存在进行中的 Git 操作")
    return match[1], branch, git(path, "rev-parse", "HEAD")


def update(path, api, config, pins, apply=False):
    name, branch, old = checkout(path)
    pin = pins.get(name)
    if not pin or not selected(config, name):
        raise Skip("未登记或未选中")
    source = branch.removeprefix("mirror/")
    expected = "mirror/" + source if source in pin.get("mirrors", []) else source
    if (branch != expected or protected(config, name, source) or protected(config, name, branch)
            or source not in config["branches"].get(name, [pin["branch"]])):
        raise Skip("当前分支不在允许更新的范围内")
    identify(api, name, pin)
    head = api.head(name, branch)
    if head == old:
        return "已是最新"
    if not apply:
        return f"{branch} 本地 {old[:8]}，Fork {head[:8]}，未改动"
    git(path, "fetch", "--no-tags", "--no-prune", "--no-recurse-submodules", "--refmap=",
        "origin", "refs/heads/" + branch)
    if git(path, "rev-parse", "FETCH_HEAD") != head or checkout(path) != (name, branch, old):
        raise Skip("检查期间远端或工作区发生变化")
    if git(path, "merge-base", old, head) != old:
        raise Skip("本地领先或历史有分歧")
    git(path, "merge", "--ff-only", "--no-overwrite-ignore", head)
    return f"已更新 {branch} {old[:8]} → {head[:8]}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--apply", action="store_true", help="快进更新，默认仅预览")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    config = json.loads((root / "config.json").read_bytes())
    pins = json.loads((root / "forks.json").read_bytes())
    validate(config, pins)
    api = GitHub("")
    failed = False
    for path in args.paths:
        try:
            print(path, update(path.resolve(), api, config, pins, args.apply))
        except Skip as exc:
            print(path, "跳过", exc)
        except (ApiError, OSError, subprocess.CalledProcessError) as exc:
            print(path, "操作失败", exc)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
