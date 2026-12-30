"""Workspace: the repositories a RepoLens server knows about.

People add a repository from the browser (a GitHub URL, or a local path when the server runs on their own
machine). A background job downloads it, mines its history into a per-repository SQLite file, and builds
the code index. Everything lives under one *home* directory:

    <home>/repos.json                 registry
    <home>/repos/<slug>/history.db    mined history
    <home>/repos/<slug>/src/          the clone (GitHub sources only)

Input is untrusted. Only https URLs on an allow-listed host are cloned, with hooks, helpers and prompts
disabled; local paths are off unless the operator enabled them.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import Settings
from .history import HistoryStore, RepoError
from .index import CodeIndex
from .web import RepoCtx

log = logging.getLogger("repolens.workspace")

ACTIVE = {"queued", "cloning", "mining"}
OWNER_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")


class WorkspaceError(ValueError):
    """A problem with what the person asked for. The message is shown to them."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class RepoEntry:
    slug: str
    name: str
    source: str                 # "github" | "local"
    location: str               # clone URL or absolute path
    status: str = "queued"      # queued | cloning | mining | ready | failed
    message: str = "Waiting to start"
    added_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    stats: dict = field(default_factory=dict)
    max_commits: int = 0        # 0 = the server default; raised by "read older history"


def parse_source(raw: str, settings: Settings, allow_local: bool) -> tuple[str, str, str, str]:
    """Return (source, location, name, slug) or raise WorkspaceError."""
    text = (raw or "").strip()
    if not text or len(text) > 300:
        raise WorkspaceError("Enter a GitHub repository, like pallets/flask or https://github.com/pallets/flask.")
    if text.startswith(("/", "~", "./", "../")) or re.match(r"^[A-Za-z]:[\\/]", text):
        if not allow_local:
            raise WorkspaceError("Local folders are turned off on this server. Add a GitHub repository instead.")
        path = Path(text).expanduser().resolve()
        if not path.is_dir():
            raise WorkspaceError(f"{path} is not a folder on this machine.")
        try:
            subprocess.run(["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"], check=True, capture_output=True, timeout=15)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
            raise WorkspaceError(f"{path} is not a git repository.") from None
        digest = hashlib.sha1(str(path).encode()).hexdigest()[:6]  # noqa: S324 - identifier, not security
        return "local", str(path), path.name, f"{_slugify(path.name)}-{digest}"

    owner_repo = text
    m = re.match(r"^(?:https?://)?(?:www\.)?([A-Za-z0-9.-]+)/(.+)$", text)
    if m and "." in m.group(1) and not OWNER_REPO.match(text):
        host, rest = m.group(1).lower(), m.group(2)
        if text.lower().startswith("http://"):
            raise WorkspaceError("Only https:// addresses are supported.")
        if host not in settings.clone_hosts:
            raise WorkspaceError(f"Only these hosts can be added: {', '.join(settings.clone_hosts)}.")
        parts = [p for p in rest.split("/") if p]
        if len(parts) < 2:
            raise WorkspaceError("That address needs an owner and a repository, like github.com/pallets/flask.")
        owner_repo = parts[0] + "/" + re.sub(r"\.git$", "", parts[1])
    else:
        host = settings.clone_hosts[0] if settings.clone_hosts else "github.com"
        owner_repo = re.sub(r"\.git$", "", text)
    if not OWNER_REPO.match(owner_repo) or ".." in owner_repo:
        raise WorkspaceError("That does not look like a repository. Try pallets/flask or https://github.com/pallets/flask.")
    owner, repo = owner_repo.split("/")
    return "github", f"https://{host}/{owner}/{repo}.git", f"{owner}/{repo}", _slugify(f"{owner}-{repo}")


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "repo"


def _dir_mb(path: Path) -> float:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            with contextlib.suppress(OSError):
                total += (Path(root) / f).lstat().st_size
    return total / 1e6


def _friendly_git_error(stderr: str) -> str:
    low = stderr.lower()
    if "not found" in low or "could not read username" in low or "authentication" in low or "repository" in low and "exist" in low:
        return "Repository not found, or it is private."
    if "could not resolve host" in low or "unable to access" in low or "failed to connect" in low:
        return "Could not reach the host. Check the address and the server's internet access."
    return "Git could not download this repository."


class Workspace:
    def __init__(self, home: str | Path, settings: Settings, workers: int = 2) -> None:
        self.settings = settings
        self.home = Path(home).expanduser().resolve()
        (self.home / "repos").mkdir(parents=True, exist_ok=True)
        self.registry = self.home / "repos.json"
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="repolens-job")
        self.entries: dict[str, RepoEntry] = {}
        self.ctx_cache: dict[str, RepoCtx] = {}
        self.external: dict[str, RepoCtx] = {}      # single-repo mode: stores supplied by the caller
        self._load()

    # ---- persistence ------------------------------------------------------------------
    def _load(self) -> None:
        if not self.registry.exists():
            return
        try:
            data = json.loads(self.registry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("could not read %s; starting empty", self.registry)
            return
        for raw in data.get("repos", []):
            try:
                e = RepoEntry(**raw)
            except TypeError:
                continue
            if e.status in ACTIVE:
                e.status, e.message = "failed", "Interrupted by a restart. Use Refresh to try again."
            self.entries[e.slug] = e

    def _save(self) -> None:
        tmp = self.registry.with_suffix(".tmp")
        tmp.write_text(json.dumps({"repos": [asdict(e) for e in self.entries.values()]}, indent=1), encoding="utf-8")
        tmp.replace(self.registry)

    def _set(self, e: RepoEntry, **kw) -> None:
        with self.lock:
            for k, v in kw.items():
                setattr(e, k, v)
            e.updated_at = time.time()
            self._save()

    # ---- public API -------------------------------------------------------------------
    @property
    def allow_local(self) -> bool:
        return bool(self.settings.allow_local_paths)

    def _backfill(self, e: RepoEntry) -> None:
        """Repositories analysed by an older version lack the newer figures; read them from the database once."""
        if e.status != "ready" or "truncated" in e.stats or not self._db(e).exists():
            return
        try:
            stats = self._stats(HistoryStore(self._db(e)))
        except Exception:
            log.warning("could not read the figures for %s", e.slug, exc_info=True)
            return
        with self.lock:
            e.stats = stats
            self._save()          # "analysed … ago" keeps its old time

    def listing(self) -> list[dict]:
        for e in list(self.entries.values()):
            self._backfill(e)
        with self.lock:
            rows = [asdict(e) for e in sorted(self.entries.values(), key=lambda e: -e.added_at)]
            for slug, c in self.external.items():
                rows.append({"slug": slug, "name": c.name, "source": "local", "location": "", "status": "ready", "message": "Ready",
                             "added_at": 0, "updated_at": 0, "stats": self._stats(c.store)})
        return rows

    def add(self, raw: str, trusted_local: bool = False) -> RepoEntry:
        source, location, name, slug = parse_source(raw, self.settings, self.allow_local or trusted_local)
        with self.lock:
            existing = self.entries.get(slug)
            if existing:
                if existing.status in ("failed",):
                    self._start(existing)
                return existing
            cap = self.settings.entitlements().limit("repos", self.settings.max_repos)
            if len(self.entries) >= cap:
                raise WorkspaceError(f"This server holds at most {cap} repositories. Remove one first.", 409)
            e = RepoEntry(slug=slug, name=name, source=source, location=location)
            self.entries[slug] = e
            (self.home / "repos" / slug).mkdir(parents=True, exist_ok=True)
            self._save()
            self._start(e)
            return e

    def commit_limit(self, e: RepoEntry) -> int:
        return e.max_commits or self.settings.max_commits

    def refresh(self, slug: str, deeper: bool = False) -> RepoEntry:
        """Fetch and read again. ``deeper`` reads four times as many commits, up to the server's hard limit."""
        e = self._entry(slug)
        if e.status in ACTIVE:
            return e
        if deeper:
            now, hard = self.commit_limit(e), self.settings.max_commits_hard
            if now >= hard:
                raise WorkspaceError(f"Already reading as much history as this server allows ({hard:,} commits).", 400)
            e.max_commits = min(hard, now * 4)
        self._start(e, refresh=True)
        return e

    def remove(self, slug: str) -> None:
        with self.lock:
            e = self._entry(slug)
            if e.status in ACTIVE:
                raise WorkspaceError("Wait for this repository to finish, then remove it.", 409)
            folder = (self.home / "repos" / e.slug).resolve()
            if folder.is_relative_to((self.home / "repos").resolve()) and folder.exists():
                shutil.rmtree(folder, ignore_errors=True)   # only our own copy; a local source folder is never touched
            self.entries.pop(slug, None)
            self.ctx_cache.pop(slug, None)
            self._save()

    def find_github(self, full_name: str) -> RepoCtx | None:
        """The ready workspace repository that mirrors ``owner/repo``, if the server has one."""
        want = full_name.lower()
        for e in list(self.entries.values()):
            if e.source == "github" and e.name.lower() == want and e.status == "ready":
                try:
                    return self.context(e.slug)
                except WorkspaceError:
                    return None
        return None

    def register_external(self, slug: str, store: HistoryStore, index: CodeIndex | None, name: str) -> None:
        self.external[slug] = RepoCtx(store, index, name)

    def context(self, slug: str) -> RepoCtx:
        if slug in self.external:
            return self.external[slug]
        e = self._entry(slug)
        with self.lock:
            if slug in self.ctx_cache:
                return self.ctx_cache[slug]
        if e.status != "ready":
            raise WorkspaceError(f"{e.name} is not ready yet: {e.message}", 409)
        store = HistoryStore(self._db(e))
        index = None
        src = self._src(e)
        if src.is_dir():
            try:
                index = CodeIndex.from_directory(src, self.settings.max_index_files)
            except Exception:   # search is a bonus; the history views still work
                log.exception("index build failed for %s", slug)
        ctx = RepoCtx(store, index, e.name)
        with self.lock:
            self.ctx_cache[slug] = ctx
        return ctx

    # ---- internals --------------------------------------------------------------------
    def _entry(self, slug: str) -> RepoEntry:
        e = self.entries.get(slug)
        if e is None:
            raise WorkspaceError("No such repository.", 404)
        return e

    def _db(self, e: RepoEntry) -> Path:
        return self.home / "repos" / e.slug / "history.db"

    def _src(self, e: RepoEntry) -> Path:
        return Path(e.location) if e.source == "local" else self.home / "repos" / e.slug / "src"

    def _start(self, e: RepoEntry, refresh: bool = False) -> None:
        self._set(e, status="queued", message="Waiting to start")
        self.pool.submit(self._job, e.slug, refresh)

    @staticmethod
    def _stats(store: HistoryStore) -> dict:
        st = store.stats()
        top = store.hotspots(1)
        return {"commits": st["commits"], "files": st["files"], "authors": st["authors"], "truck_factor": st["truck_factor"],
                "riskiest": top[0]["path"] if top else None, "first_commit": st["first_commit"], "last_commit": st["last_commit"],
                "truncated": st["truncated"], "limit": st["limit"]}

    def _git_env(self) -> dict[str, str]:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true", "GIT_OPTIONAL_LOCKS": "0"}
        if self.settings.clone_with_token and self.settings.github_token:
            # Passed through the environment, not the command line, so it never shows up in `ps`.
            cred = base64.b64encode(f"x-access-token:{self.settings.github_token}".encode()).decode()
            env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                       GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {cred}")
        return env

    def _git(self, args: list[str], cwd: Path | None = None) -> None:
        safe = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-c", "core.hooksPath=/dev/null",
                "-c", "core.fsmonitor=false", "-c", "credential.helper=", "-c", "submodule.recurse=false"]
        try:
            subprocess.run(["git", *safe, *args], cwd=cwd, env=self._git_env(), capture_output=True, text=True, check=True,
                           timeout=self.settings.clone_timeout, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise RepoError(f"Downloading took longer than {self.settings.clone_timeout} seconds.") from None
        except subprocess.CalledProcessError as exc:
            log.warning("git %s failed: %s", args[0], (exc.stderr or "").strip()[-300:])
            raise RepoError(_friendly_git_error(exc.stderr or "")) from None

    def _job(self, slug: str, refresh: bool) -> None:
        e = self.entries.get(slug)
        if e is None:
            return
        try:
            src = self._src(e)
            if e.source == "github":
                self._set(e, status="cloning", message="Downloading history from GitHub")
                depth = str(self.commit_limit(e))
                if refresh and (src / ".git").is_dir():
                    self._git(["fetch", "--depth", depth, "--no-tags", "origin", "HEAD"], cwd=src)
                    self._git(["reset", "--hard", "FETCH_HEAD"], cwd=src)
                else:
                    shutil.rmtree(src, ignore_errors=True)
                    self._git(["clone", "--depth", depth, "--single-branch", "--no-tags", "--no-recurse-submodules", e.location, str(src)])
                size = _dir_mb(src)
                if size > self.settings.max_repo_mb:
                    shutil.rmtree(src, ignore_errors=True)
                    raise RepoError(f"This repository is {size:,.0f} MB, over the {self.settings.max_repo_mb} MB limit.")
            self._set(e, status="mining", message="Reading commits and building the risk map")
            store = HistoryStore(self._db(e))
            store.ingest_repo(src, self.commit_limit(e))
            stats = self._stats(store)
            if stats["commits"] == 0:
                raise RepoError("This repository has no commits to analyse.")
            with self.lock:
                self.ctx_cache.pop(e.slug, None)
            self._set(e, status="ready", message="Ready", stats=stats)
            log.info("repository ready: %s (%s commits)", e.slug, stats["commits"])
        except RepoError as exc:
            self._set(e, status="failed", message=str(exc))
        except Exception:
            log.exception("job failed for %s", slug)
            self._set(e, status="failed", message="Something went wrong while analysing this repository.")
