"""``repolens init``: put RepoLens into a repository's daily workflow with one command.

Each step is safe to repeat. Nothing that already exists is overwritten: files are merged into or skipped,
and every step reports what it did.
"""
from __future__ import annotations

import json
import re
import stat
import subprocess
from pathlib import Path

from .history import HistoryStore, RepoError

HOOK_COMMAND = "repolens hook"
HOOK_MARK = "Added by `repolens init`"
ACTION_REF = re.compile(r"^[\w.-]+/[\w.-]+@[\w./-]+$")
GIT_TIMEOUT = 30


def _git(root: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RepoError(f"Could not run git: {exc}") from exc
    if out.returncode:
        raise RepoError(out.stderr.strip() or "git failed")
    return out.stdout.strip()


def find_root(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_dir():
        raise RepoError(f"{path} is not a folder.")
    try:
        return Path(_git(p, "rev-parse", "--show-toplevel"))
    except RepoError as exc:
        raise RepoError(f"{path} is not inside a git repository.") from exc


def ensure_gitignore(root: Path, dry: bool) -> str:
    f = root / ".gitignore"
    text = f.read_text(encoding="utf-8") if f.exists() else ""
    if any(line.strip().rstrip("/") in (".repolens", "/.repolens") for line in text.splitlines()):
        return "already ignores .repolens/"
    if not dry:
        f.write_text(text + ("" if not text or text.endswith("\n") else "\n") + ".repolens/\n", encoding="utf-8")
    return "added .repolens/ to .gitignore (the history database is local)"


def merge_claude_hook(root: Path, ask_on: bool, dry: bool) -> str:
    f = root / ".claude" / "settings.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError):
        return f"skipped: {f.relative_to(root)} exists but is not valid JSON, so it was left alone"
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    pre = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(data, dict) or not isinstance(hooks, dict) or not isinstance(pre, list):
        return f"skipped: {f.relative_to(root)} has hooks in a shape that was not expected, so it was left alone"
    if any(HOOK_COMMAND in str(h.get("command", "")) for e in pre if isinstance(e, dict) for h in e.get("hooks", []) if isinstance(h, dict)):
        return "Claude Code hook already set up"
    command = HOOK_COMMAND + (" --ask-on review_first" if ask_on else "")
    pre.append({"matcher": "Edit|Write|MultiEdit", "hooks": [{"type": "command", "command": command}]})
    hooks["PreToolUse"] = pre
    data["hooks"] = hooks
    if not dry:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return "added the Claude Code hook to .claude/settings.json" + (" (asks before editing the riskiest files)" if ask_on else "")


PRE_COMMIT = f"""#!/bin/sh
# {HOOK_MARK}. Delete this file to stop.
# Stops a commit only when the staged files need a review first; it never blocks when RepoLens or its history is missing.
command -v repolens >/dev/null 2>&1 || exit 0
[ -f .repolens/history.db ] || exit 0
repolens preflight --staged --fail-on review_first
"""


def write_pre_commit(root: Path, dry: bool) -> str:
    hooks_dir = Path(_git(root, "rev-parse", "--git-path", "hooks"))
    if not hooks_dir.is_absolute():
        hooks_dir = root / hooks_dir
    f = hooks_dir / "pre-commit"
    if f.exists():
        return "pre-commit hook already exists; add this line to it yourself: repolens preflight --staged --fail-on review_first" \
            if HOOK_MARK not in f.read_text(encoding="utf-8", errors="replace") else "pre-commit hook already set up"
    if not dry:
        hooks_dir.mkdir(parents=True, exist_ok=True)
        f.write_text(PRE_COMMIT, encoding="utf-8")
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return "added a git pre-commit hook (stops only a commit that needs a review first)"


WORKFLOW = """name: RepoLens review
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0          # the review needs the history
      - uses: {ref}
"""


def write_workflow(root: Path, ref: str, dry: bool) -> str:
    if not ACTION_REF.match(ref):
        raise RepoError("--action must look like owner/repository@version, for example acme/repolens@v0.")
    f = root / ".github" / "workflows" / "repolens.yml"
    if f.exists():
        return "pull request workflow already exists, left alone"
    if not dry:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(WORKFLOW.format(ref=ref), encoding="utf-8")
    return f"added .github/workflows/repolens.yml using {ref}"


def run_init(path: str, *, ingest: bool = True, ask_on: bool = False, pre_commit: bool = False, action: str = "",
             dry_run: bool = False, max_commits: int = 3000, max_files_per_commit: int = 20) -> tuple[Path, list[str]]:
    """Set RepoLens up in the repository containing ``path``. Returns the repository root and one line per step."""
    root = find_root(path)
    if action and not ACTION_REF.match(action):
        raise RepoError("--action must look like owner/repository@version, for example acme/repolens@v0.")
    steps: list[str] = []
    if ingest:
        if dry_run:
            steps.append("would read the git history into .repolens/history.db")
        else:
            db = root / ".repolens" / "history.db"
            db.parent.mkdir(exist_ok=True)
            st = HistoryStore(str(db)).ingest_repo(str(root), max_commits, max_files_per_commit, "HEAD")
            steps.append(f"read the git history into .repolens/history.db ({st.commits} commits, {st.files} files)")
    steps.append(ensure_gitignore(root, dry_run))
    steps.append(merge_claude_hook(root, ask_on, dry_run))
    if pre_commit:
        steps.append(write_pre_commit(root, dry_run))
    if action:
        steps.append(write_workflow(root, action, dry_run))
    return root, steps
