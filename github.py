"""Thin GitHub REST client (httpx). Injectable transport makes it fully testable."""
from __future__ import annotations

import base64

import httpx

API = "https://api.github.com"


class GitHubClient:
    def __init__(self, token: str, client: httpx.Client | None = None, api_url: str = API) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "repolens",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.client = client or httpx.Client(base_url=api_url.rstrip("/"), headers=headers, timeout=30)

    def _get(self, path: str, **kw) -> httpx.Response:
        r = self.client.get(path, **kw)
        r.raise_for_status()
        return r

    # -- pull requests ------------------------------------------------------
    def get_pr_diff(self, repo: str, number: int) -> str:
        return self._get(f"/repos/{repo}/pulls/{number}", headers={"Accept": "application/vnd.github.v3.diff"}).text

    def get_pr(self, repo: str, number: int) -> dict:
        return self._get(f"/repos/{repo}/pulls/{number}").json()

    def post_review(self, repo: str, number: int, commit_sha: str, body: str, comments: list[dict]) -> None:
        payload = {"commit_id": commit_sha, "body": body, "event": "COMMENT", "comments": comments}
        r = self.client.post(f"/repos/{repo}/pulls/{number}/reviews", json=payload)
        if r.status_code == 422 and comments:
            # An inline position can be rejected if the line is not in the diff; fall back to a plain review.
            r = self.client.post(f"/repos/{repo}/pulls/{number}/reviews", json={**payload, "comments": []})
        r.raise_for_status()

    # -- comments (idempotent via marker) -----------------------------------
    def upsert_comment(self, repo: str, number: int, body: str, marker: str) -> None:
        comments = self._get(f"/repos/{repo}/issues/{number}/comments", params={"per_page": 100}).json()
        for c in comments:
            if marker in (c.get("body") or ""):
                self.client.patch(f"/repos/{repo}/issues/comments/{c['id']}", json={"body": body}).raise_for_status()
                return
        self.client.post(f"/repos/{repo}/issues/{number}/comments", json={"body": body}).raise_for_status()

    # -- issues -------------------------------------------------------------
    def add_labels(self, repo: str, number: int, labels: list[str]) -> None:
        self.client.post(f"/repos/{repo}/issues/{number}/labels", json={"labels": labels}).raise_for_status()

    def list_open_issues(self, repo: str, limit: int = 100) -> list[dict]:
        items = self._get(f"/repos/{repo}/issues", params={"state": "open", "per_page": min(limit, 100)}).json()
        return [i for i in items if "pull_request" not in i]

    # -- repository contents ------------------------------------------------
    def fetch_repo_files(self, repo: str, ref: str, max_files: int = 150, max_bytes: int = 100_000) -> dict[str, str]:
        from .index import INDEXABLE, SKIP_DIRS

        tree = self._get(f"/repos/{repo}/git/trees/{ref}", params={"recursive": "1"}).json().get("tree", [])
        files: dict[str, str] = {}
        for node in tree:
            path = node["path"]
            if node["type"] != "blob" or not path.lower().endswith(INDEXABLE):
                continue
            if any(part in SKIP_DIRS for part in path.split("/")) or node.get("size", 0) > max_bytes:
                continue
            blob = self._get(f"/repos/{repo}/git/blobs/{node['sha']}").json()
            try:
                files[path] = base64.b64decode(blob["content"]).decode("utf-8")
            except (UnicodeDecodeError, KeyError):
                continue
            if len(files) >= max_files:
                break
        return files
