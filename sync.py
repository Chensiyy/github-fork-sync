"""Discover public forks, pin their original parents and fast-forward approved refs."""

import html
import json
import os
import re
import sys
from pathlib import Path

from github_api import ApiError, GitHub


class Skip(Exception):
    """An expected condition requiring no write."""


def repo_name(name):
    if not re.fullmatch(r"[\w-]+/[\w.-]+", name, re.ASCII) or name.split("/")[1] in (".", ".."):
        raise ValueError("仓库名必须为 owner/repo")
    return name


def valid_branch(name):
    return (isinstance(name, str) and name and ".." not in name and "@{" not in name
            and not re.search(r"[\x00-\x20\x7f~^:?*\[\\]", name)
            and not name.endswith(".") and not name.startswith("-")
            and all(part and not part.startswith(".") and not part.endswith(".lock")
                    for part in name.split("/")))


def protected(config, name, branch):
    return (branch in config["protected_branches"]
            or branch in config.get("protected_by_repo", {}).get(name, ()))


def validate(config, pins):
    if set(config) - {"protected_by_repo"} != {"include", "exclude", "protected_branches", "branches"}:
        raise ValueError("请核对 config.json 字段")
    per_repo = config.get("protected_by_repo", {})
    if not all(isinstance(item, dict) for item in (config["branches"], per_repo, pins)):
        raise ValueError("branches、protected_by_repo 和 forks.json 必须是对象")
    for key in ("include", "exclude"):
        if not isinstance(config[key], list):
            raise ValueError(f"{key} 必须是仓库列表")
        for name in config[key]:
            repo_name(name)
    for name in config["branches"].keys() | per_repo.keys():
        repo_name(name)
    for name, pin in pins.items():
        repo_name(name)
        repo_name(pin["upstream"])
        mirrors = pin.get("mirrors", [])
        if not isinstance(mirrors, list) or not all(
            valid_branch(b) and not b.startswith("mirror/") for b in mirrors
        ):
            raise ValueError("forks.json 镜像登记无效")
        if not valid_branch(pin["branch"]) or not all(
            type(pin[k]) is int and pin[k] > 0
            for k in ("fork_id", "owner_id", "upstream_id", "upstream_owner_id")
        ):
            raise ValueError("forks.json 登记信息无效")
    for names in [config["protected_branches"], *config["branches"].values(), *per_repo.values()]:
        if not isinstance(names, list) or not all(valid_branch(b) for b in names):
            raise ValueError("请核对分支列表")


def require_public(repo, name):
    if (repo["full_name"] != name or repo["visibility"] != "public"
            or repo["private"] or repo["archived"] or repo["disabled"]):
        raise Skip("仓库改名、非公开、已归档或已禁用")


def identify(api, name, pin):
    fork = api.repository(name)
    require_public(fork, name)
    parent = fork.get("parent")
    if not fork["fork"] or not parent:
        raise Skip("Fork 关系已解除")
    upstream = repo_name(parent["full_name"])
    info = {
        "fork_id": fork["id"],
        "owner_id": fork["owner"]["id"],
        "upstream": upstream,
        "upstream_id": parent["id"],
        "upstream_owner_id": parent["owner"]["id"],
    }
    if pin is not None and any(pin[k] != v for k, v in info.items()):
        raise Skip("仓库身份或上游关系已变化")
    source = api.repository(upstream)
    require_public(source, upstream)
    if (source["id"], source["owner"]["id"]) != (info["upstream_id"], info["upstream_owner_id"]):
        raise Skip("上游身份不匹配")
    info["branch"] = pin["branch"] if pin else source["default_branch"]
    if not valid_branch(info["branch"]):
        raise Skip("无法确定默认分支")
    return info


def target_head(api, name, branch):
    # Only a missing destination ref may be created. Source/API errors propagate.
    try:
        return api.head(name, branch)
    except ApiError as error:
        if error.status != 404:
            raise
        return None


def check_branch(api, name, pin, branch, apply, config):
    source = pin["upstream"]
    mirror = "mirror/" + branch
    managed = branch in pin.get("mirrors", [])
    original = mirror if managed else branch
    target = original
    if protected(config, name, target):
        raise Skip(f"{target} 受保护，跳过")
    base = target_head(api, name, target)
    head = api.head(source, branch)
    if managed and base is None:
        raise Skip(f"已登记的 {mirror} 不存在，保留原分支，请复核")
    if base == head:
        return f"{target} 已是最新"
    status = api.compare(name, base, head) if base is not None else "missing"
    if status == "behind":
        return f"{target} 领先，保留现状"
    if status == "diverged" and not managed:
        if protected(config, name, mirror):
            raise Skip(f"{mirror} 受保护，保留原分支")
        if target_head(api, name, mirror) is not None:
            raise Skip(f"{mirror} 已存在且未登记，不接管，保留原分支")
        target = mirror
    elif status != "ahead" and base is not None:
        return f"{target} 无法快进，保留现状"

    creating = base is None or target != original
    if not apply:
        if creating:
            return f"将新建 {target} → {head[:8]}"
        return f"{target} 可快进 {base[:8]} → {head[:8]}"

    identify(api, name, pin)
    if api.head(source, branch) != head or target_head(api, name, original) != base:
        raise Skip("检查期间分支有变化，稍后重试")
    if creating:
        api.create(name, target, head)
        if target == mirror:
            pin["mirrors"] = sorted([*pin.get("mirrors", []), branch])
            return f"已保留 {branch}，新建 {mirror} → {head[:8]}"
        return f"已新建 {target} → {head[:8]}"
    api.advance(name, target, head)
    return f"已更新 {target} {base[:8]} → {head[:8]}"


class Report:
    def __init__(self):
        self.rows = []
        self.failed = False

    def add(self, name, source, branch, detail):
        self.rows.append((name, source, branch, detail))

    def error(self, name, source, branch, error):
        if isinstance(error, Skip):
            detail = str(error)
        elif error.status in (301, 302, 307, 308, 404, 410):
            detail = f"仓库或分支不可用，跳过 ({error.status})"
        else:
            self.failed = True
            detail = f"{error}，请核查权限、分支规则或网络"
        self.add(name, source, branch, detail)

    def render(self, mode):
        lines = [f"## Fork sync · {mode}", "", "| Fork | 上游 | 分支 | 结果 |", "|---|---|---|---|"]
        for row in self.rows:
            cells = [html.escape(s).replace("|", "&#124;").replace("[", "&#91;")
                     .replace("`", "&#96;") for s in row]
            lines.append("| " + " | ".join(cells) + " |")
        if not self.rows:
            lines.append("| - | - | - | 没有符合条件的公开 Fork |")
        return "\n".join(lines) + "\n"


def selected(config, name):
    if any(name.casefold() == blocked.casefold() for blocked in config["exclude"]):
        return False
    return not config["include"] or name in config["include"]


def run(api, manager, config, pins, mode, report, auto_register=False):
    validate(config, pins)
    owner = repo_name(manager).split("/")[0]
    found = set(api.forks(owner))
    known_ids = {pin["fork_id"] for pin in pins.values()}
    additions = {}
    for name in sorted(found | set(pins)):
        if (not repo_name(name).startswith(owner + "/") or name == manager
                or not selected(config, name)):
            continue
        pin = pins.get(name)
        if name not in found:
            report.add(name, pin["upstream"], "-", "已不在公开 Fork 列表，保留登记")
            continue
        try:
            info = identify(api, name, pin)
            if pin is None and info["fork_id"] in known_ids:
                raise Skip("同一 Fork 已用其他名称登记，请核对")
        except (ApiError, Skip) as error:
            report.error(name, pin["upstream"] if pin else "-", "-", error)
            continue

        source = info["upstream"]
        if mode == "register" or (mode == "sync" and not pin and auto_register):
            if pin is None:
                additions[name] = info
                known_ids.add(info["fork_id"])
            report.add(name, source, info["branch"], "已登记" if pin else "待写入登记表，未改动 Fork")
            continue
        if mode == "sync" and not pin:
            report.add(name, source, info["branch"], "未登记，跳过")
            continue

        if pin:
            info = dict(pin)
        branches = config["branches"].get(name, [info["branch"]])
        for branch in dict.fromkeys(branches):
            if protected(config, name, branch) or branch.startswith("mirror/"):
                report.add(name, source, branch, "受保护，跳过")
                continue
            try:
                result = check_branch(api, name, info, branch, mode == "sync", config)
                report.add(name, source, branch, result if pin else "未登记 · " + result)
            except (ApiError, Skip) as error:
                report.error(name, source, branch, error)
        if pin and info != pin:
            additions[name] = info
    return additions


def main():
    mode = os.getenv("MODE", "preview")
    if mode not in {"preview", "register", "sync"}:
        raise ValueError("MODE 必须是 preview、register 或 sync")
    manager = os.environ["GITHUB_REPOSITORY"]
    api = GitHub(os.environ["GH_TOKEN"], os.getenv("FORK_SYNC_TOKEN"))
    if mode == "sync" and not api.write_token:
        raise ValueError("请先配置 FORK_SYNC_TOKEN")
    original = Path("forks.json").read_bytes()
    pins = json.loads(original)
    config = json.loads(Path("config.json").read_bytes())
    report = Report()
    try:
        additions = run(api, manager, config, pins, mode, report,
                        os.getenv("AUTO_REGISTER") == "true")
        if additions:
            api.save(manager, os.environ["DEFAULT_BRANCH"], original, pins | additions)
            report.add(manager, "-", "-", f"forks.json 已更新 {len(additions)} 项仓库或镜像登记")
    except ApiError as error:
        report.add(manager, "-", "-", f"扫描或登记失败，需复核 forks.json · {error}")
        report.failed = True

    summary = report.render(mode)
    print(summary)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            output.write(summary)
    return int(report.failed)


if __name__ == "__main__":
    sys.exit(main())
