"""GitHub App / webhook server.

Events handled
  pull_request (opened, synchronize, reopened)  -> review, upsert one summary comment + inline comments
  issues (opened)                               -> triage, label, comment
  issue_comment (created) "/repolens ask ..."   -> cited answer about the codebase
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import tempfile
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .agents import answer_question, review_diff, triage_issue
from .config import Settings
from .github import GitHubClient
from .hardening import install as install_guards
from .history import HistoryStore
from .index import CodeIndex
from .llm import LLM, make_llm
from .web import RepoCtx, build_router, mount_ui
from .workspace import Workspace, WorkspaceError

log = logging.getLogger("repolens.server")

REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TRUSTED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}


class AddRepo(BaseModel):
    source: str = Field(min_length=1, max_length=300)


def verify_signature(secret: str, body: bytes, signature: str | None) -> bool:
    if not secret:
        return False  # refuse to run unauthenticated
    if not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def create_app(settings: Settings | None = None, gh: GitHubClient | None = None, llm: LLM | None = None,
               store: HistoryStore | None = None, code_index: CodeIndex | None = None,
               repo_name: str = "", workspace: Workspace | None = None, home: str | Path | None = None) -> FastAPI:
    settings = settings or Settings()
    gh = gh or GitHubClient(settings.github_token, api_url=settings.github_api_url)
    llm = llm or make_llm(settings)
    ent = settings.entitlements()
    app = FastAPI(title="RepoLens", version="0.2.0")

    install_guards(app, settings)
    fixed: RepoCtx | None = None
    legacy = store is not None          # a caller handed us one ready-made store (tests, embedding)
    ws = workspace or Workspace(home or settings.home or (tempfile.mkdtemp(prefix="repolens-") if legacy else Path.home() / ".repolens"), settings)
    app.state.workspace = ws
    if legacy:
        assert store is not None
        fixed = RepoCtx(store, code_index, repo_name or "repository")
        ws.register_external("default", fixed.store, fixed.index, fixed.name)
        app.include_router(build_router(lambda: fixed, llm, ent=ent))

    def repo_ctx(slug: str) -> RepoCtx:
        try:
            return ws.context(slug)
        except WorkspaceError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    app.include_router(build_router(repo_ctx, llm, prefix="/api/r/{slug}", ent=ent))

    @app.get("/api/repos")
    def list_repos() -> dict:
        return {"repos": ws.listing(), "history_limit_max": settings.max_commits_hard, "allow_local": ws.allow_local, "hosts": settings.clone_hosts,
                "max_repos": ent.limit("repos", settings.max_repos), "llm": llm.online, "plan": ent.plan.name}

    @app.post("/api/repos", status_code=202)
    def add_repo(req: AddRepo) -> dict:
        try:
            return asdict(ws.add(req.source))
        except WorkspaceError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @app.post("/api/repos/{slug}/refresh", status_code=202)
    def refresh_repo(slug: str, deeper: bool = False) -> dict:
        try:
            return asdict(ws.refresh(slug, deeper))
        except WorkspaceError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @app.delete("/api/repos/{slug}", status_code=204)
    def delete_repo(slug: str) -> Response:
        try:
            ws.remove(slug)
        except WorkspaceError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        return Response(status_code=204)

    mount_ui(app)
    index_cache: dict[tuple[str, str], CodeIndex] = {}
    seen_deliveries: OrderedDict[str, None] = OrderedDict()

    def get_index(repo: str, ref: str) -> CodeIndex:
        key = (repo, ref)
        if key not in index_cache:
            if len(index_cache) > 16:
                index_cache.pop(next(iter(index_cache)))
            index_cache[key] = CodeIndex.from_files(gh.fetch_repo_files(repo, ref, settings.max_index_files))
        return index_cache[key]

    def handle_pr(payload: dict) -> None:
        repo = payload["repository"]["full_name"]
        pr = payload["pull_request"]
        try:
            diff = gh.get_pr_diff(repo, pr["number"])
            try:
                index = get_index(repo, pr["base"]["ref"])
            except Exception:  # indexing is a bonus; never block the review on it
                log.exception("index build failed for %s", repo)
                index = None
            known = ws.find_github(repo) or (fixed if legacy else None)
            history = known.store if known is not None and known.store.has_data() else None
            result = review_diff(diff, index, llm, history)
            body = result.to_markdown(settings.bot_marker)
            inline = result.inline_comments()
            if inline:
                gh.post_review(repo, pr["number"], pr["head"]["sha"], body, inline)
            else:
                gh.upsert_comment(repo, pr["number"], body, settings.bot_marker)
        except Exception:
            log.exception("PR review failed for %s#%s", repo, pr.get("number"))

    def handle_issue(payload: dict) -> None:
        repo = payload["repository"]["full_name"]
        issue = payload["issue"]
        try:
            try:
                index = get_index(repo, payload["repository"].get("default_branch", "main"))
            except Exception:
                index = None
            result = triage_issue(
                issue["title"], issue.get("body") or "", gh.list_open_issues(repo), index, llm, issue["number"]
            )
            gh.add_labels(repo, issue["number"], result.labels + [result.priority])
            gh.upsert_comment(repo, issue["number"], result.to_markdown(settings.bot_marker), settings.bot_marker)
        except Exception:
            log.exception("triage failed for %s#%s", repo, issue.get("number"))

    def handle_comment(payload: dict) -> None:
        body = (payload["comment"].get("body") or "").strip()
        if not body.lower().startswith("/repolens ask"):
            return
        question = body[len("/repolens ask"):].strip()
        if not question:
            return
        repo = payload["repository"]["full_name"]
        try:
            index = get_index(repo, payload["repository"].get("default_branch", "main"))
            result = answer_question(question, index, llm)
            note = "" if result.grounded else "\n\n_Some references could not be verified against the code._"
            gh.client.post(
                f"/repos/{repo}/issues/{payload['issue']['number']}/comments",
                json={"body": f"{settings.bot_marker}\n{result.answer}{note}"},
            ).raise_for_status()
        except Exception:
            log.exception("ask failed for %s", repo)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> Response:
        ready = fixed.store.has_data() if legacy and fixed is not None else True
        return JSONResponse({"ready": ready}, status_code=200 if ready else 503)

    @app.post("/webhook")
    async def webhook(
        request: Request,
        background: BackgroundTasks,
        x_github_event: str = Header(default=""),
        x_hub_signature_256: str | None = Header(default=None),
    ) -> dict:
        if (request.headers.get("content-length") or "0").isdigit() and int(request.headers["content-length"]) > 25 * 1024 * 1024:   # GitHub's own payload cap
            raise HTTPException(status_code=413, detail="payload too large")
        raw = await request.body()
        if not verify_signature(settings.webhook_secret, raw, x_hub_signature_256):
            raise HTTPException(status_code=401, detail="invalid signature")
        delivery = request.headers.get("x-github-delivery", "")
        if delivery and delivery in seen_deliveries:      # GitHub retries and replays: act once per delivery
            return {"ignored": "duplicate delivery"}
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
            full_name = (payload.get("repository") or {}).get("full_name", "")
            if x_github_event != "ping" and not REPO_NAME.match(str(full_name)):
                raise ValueError("bad repository name")
        except ValueError:
            raise HTTPException(status_code=400, detail="malformed payload") from None
        if delivery:
            seen_deliveries[delivery] = None
            while len(seen_deliveries) > 2048:
                seen_deliveries.popitem(last=False)
        action = payload.get("action")

        if x_github_event == "pull_request" and action in {"opened", "synchronize", "reopened"}:
            background.add_task(handle_pr, payload)
            return {"accepted": "review"}
        if x_github_event == "issues" and action == "opened":
            background.add_task(handle_issue, payload)
            return {"accepted": "triage"}
        if x_github_event == "issue_comment" and action == "created":
            # Ignore our own comments to avoid loops.
            if settings.bot_marker in ((payload.get("comment") or {}).get("body") or ""):
                return {"ignored": "own comment"}
            # Each answer costs model spend and API calls, so only people with repo access can ask.
            if (payload.get("comment") or {}).get("author_association") not in TRUSTED_ASSOCIATIONS:
                return {"ignored": "commenter lacks repository access"}
            background.add_task(handle_comment, payload)
            return {"accepted": "ask"}
        return {"ignored": x_github_event}

    return app
