"""Small REST client. Only ref updates use the cross-repository credential."""

import base64
import hashlib
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ApiError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"GitHub API {status}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GitHub:
    def __init__(self, token, write_token=""):
        self.token = token
        self.write_token = write_token
        self.http = build_opener(NoRedirect())

    def request(self, path, method="GET", body=None):
        token = self.write_token if method in ("POST", "PATCH") else self.token
        if not token and method != "GET":
            raise ApiError("缺少访问令牌")
        request = Request(
            "https://api.github.com" + path,
            method=method,
            headers={
                **({"Authorization": "Bearer " + token} if token else {}),
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2026-03-10",
                "User-Agent": "github-fork-sync",
            },
            data=None if body is None else json.dumps(body).encode(),
        )
        try:
            with self.http.open(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            exc.close()
            raise ApiError(exc.code) from None
        except (URLError, OSError, HTTPException, ValueError):
            raise ApiError("网络异常或响应无效") from None

    def forks(self, owner):
        page = 1
        while True:
            rows = self.request(
                f"/users/{owner}/repos?type=owner&sort=full_name&per_page=100&page={page}"
            )
            for row in rows:
                if row["fork"] and row["visibility"] == "public":
                    yield row["full_name"]
            if len(rows) < 100:
                return
            page += 1

    def repository(self, name):
        return self.request(f"/repos/{name}")

    def head(self, name, branch):
        ref = self.request(f"/repos/{name}/git/ref/heads/{quote(branch, safe='/')}")
        obj = ref["object"]
        if (ref["ref"] != "refs/heads/" + branch or obj["type"] != "commit"
                or not re.fullmatch("[0-9a-f]{40}", obj["sha"])):
            raise ApiError("分支响应不匹配")
        return obj["sha"]

    def compare(self, name, base, head):
        return self.request(f"/repos/{name}/compare/{base}...{head}?per_page=1")["status"]

    def create(self, name, branch, sha):
        # POST only. A competing creator must never turn this into a PATCH.
        ref = "refs/heads/" + branch
        try:
            result = self.request(f"/repos/{name}/git/refs", "POST", {"ref": ref, "sha": sha})
        except ApiError as error:
            raise ApiError(f"创建 {branch} 未确认 ({error.status})") from None
        if result["ref"] != ref or result["object"]["sha"] != sha:
            raise ApiError("创建响应不匹配，请复查")

    def advance(self, name, branch, sha):
        # PATCH an existing ref only. GitHub checks ancestry again on the server.
        try:
            result = self.request(
                f"/repos/{name}/git/refs/heads/{quote(branch, safe='/')}",
                "PATCH", {"sha": sha, "force": False},
            )
        except ApiError as error:
            # A write-only 404 can also mean the PAT cannot access this fork.
            raise ApiError(f"更新未确认 ({error.status})") from None
        if result["object"]["sha"] != sha or result["ref"] != "refs/heads/" + branch:
            raise ApiError("写入响应不匹配，请复查")

    def save(self, manager, branch, original, pins):
        # The blob SHA prevents a stale run from replacing newer registrations.
        blob = f"blob {len(original)}\0".encode() + original
        content = json.dumps(pins, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        self.request(f"/repos/{manager}/contents/forks.json", "PUT", {
            "message": "Update fork and mirror registrations",
            "branch": branch,
            "sha": hashlib.sha1(blob).hexdigest(),
            "content": base64.b64encode(content.encode()).decode(),
        })
