"""Reading git: turns ``git log --numstat`` into commit records.

Everything that touches the git binary lives here. The rest of the code base works with
CommitRecord objects and never runs git itself, so a different source (a hosted API, a
fixture) only needs to produce the same records.
"""
from __future__ import annotations

import os
import re
import secrets
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .diff import is_code_path, is_test_path

MODULE_ROOTS = {"src", "lib", "app", "apps", "packages", "internal", "pkg", "cmd"}

IGNORED = re.compile(
    r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Cargo\.lock|go\.sum|Pipfile\.lock|"
    r"composer\.lock|(?:CHANGELOG|CHANGES|HISTORY)(?:\.(?:md|rst|txt|adoc))?|node_modules/.*)$"
    r"|^(?:vendor|dist|build)/"
    r"|\.(min\.js|min\.css|lock|map|svg|png|jpe?g|gif|ico|pdf|woff2?)$",
    re.I,
)

BOT = re.compile(r"\[bot\]|dependabot|renovate|pre-commit-ci|github-actions|greenkeeper|snyk-bot|mergify|imgbot|weblate|transifex|allcontributors", re.I)
DOC_EXT = (".md", ".rst", ".txt", ".adoc")
CONFIG_EXT = (".yml", ".yaml", ".toml", ".ini", ".cfg", ".json", ".conf", ".env")


@dataclass
class CommitRecord:
    hash: str
    name: str
    email: str
    ts: int
    subject: str
    files: list[tuple[str, int, int]]
    renames: list[tuple[str, str]] = field(default_factory=list)


def module_of(path: str) -> str:
    parts = path.split("/")
    if len(parts) == 1:
        return "(root)"
    if parts[0] in MODULE_ROOTS and len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def kind_of(path: str) -> str:
    """source / test / config / docs / other. Hotspots default to source+test so CI churn can't dominate."""
    p = path.lower()
    if is_test_path(path) and is_code_path(path):
        return "test"
    if p.endswith(DOC_EXT) or p.startswith(("docs/", "doc/")):
        return "docs"
    if p.startswith((".github/", ".circleci/", ".vscode/")) or p.endswith(CONFIG_EXT) or p.rsplit("/", 1)[-1].startswith(".") \
            or p.rsplit("/", 1)[-1] in {"dockerfile", "makefile", "tox.ini", "setup.cfg", "manifest.in"}:
        return "config"
    return "source" if is_code_path(path) else "other"


class RepoError(RuntimeError):
    """The path is not a git repository we can read. The message is meant for people."""


_REV = re.compile(r"^[A-Za-z0-9._/@^~+-]{1,200}$")


def _check_rev(rev: str) -> str:
    """A revision is passed to git as an argument, so it must look like one and never like an option."""
    if not _REV.match(rev) or rev.startswith("-"):
        raise RepoError(f"'{rev}' is not a usable revision. Use a branch, tag or commit hash.")
    return rev


def mine_git(repo: str | Path, max_commits: int = 3000, rev: str = "HEAD") -> list[CommitRecord]:
    """Newest-first commit records. Uses mailmap-resolved names (%aN/%aE). ``rev`` is the tip to read from."""
    # Commit subjects and author names are attacker-controlled, so the separators are random
    # per run: nobody can forge a record boundary by putting control characters in a message.
    nonce = secrets.token_hex(8)
    rec, sep = f"@@{nonce}-R@@", f"@@{nonce}-F@@"
    fmt = f"{rec}%H{sep}%aN{sep}%aE{sep}%at{sep}%s"
    try:
        out = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-c", "core.fsmonitor=false", "-c", "core.pager=cat", "-c", "log.showSignature=false",
             "-C", str(repo), "log", "--no-show-signature", "--no-merges", "--numstat", "-z", "-M", f"-n{max_commits}", f"--format={fmt}", _check_rev(rev), "--"],
            capture_output=True, text=True, check=True, encoding="utf-8", errors="replace",
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"},
        ).stdout
    except subprocess.CalledProcessError as e:
        err = (e.stderr or "").strip()
        if "does not have any commits" in err or (rev == "HEAD" and "bad revision 'HEAD'" in err):
            return []
        if "bad revision" in err or "unknown revision" in err:
            raise RepoError(f"The revision '{rev}' was not found in {repo}. In CI, check out with fetch-depth: 0.") from e
        raise RepoError(f"{repo} is not a readable git repository" + (f" ({err.splitlines()[-1]})" if err else "")) from e
    except FileNotFoundError as e:
        raise RepoError("git is not installed or not on PATH") from e
    records: list[CommitRecord] = []
    for block in out.split(rec):
        header, nul, body = block.partition("\0")      # with -z the header ends at a NUL and the file list follows
        if not nul:
            continue
        parts = header.split(sep)
        if len(parts) < 5:
            continue
        h, name, email, ts, subject = parts[0], parts[1], parts[2], parts[3], sep.join(parts[4:])
        files: list[tuple[str, int, int]] = []
        renames: list[tuple[str, str]] = []
        toks = body.lstrip("\n").split("\0")
        i = 0
        while i < len(toks):
            cols = toks[i].split("\t", 2)             # paths may contain tabs, " => " or newlines, so nothing else is split
            i += 1
            if len(cols) != 3:
                continue
            a_, d_, path = cols
            if path == "":                            # a rename: the old and new paths are the next two entries
                if i + 1 >= len(toks):
                    break
                renames.append((toks[i], toks[i + 1]))
                path = toks[i + 1]
                i += 2
            files.append((path, int(a_) if a_.isdigit() else 0, int(d_) if d_.isdigit() else 0))
        records.append(CommitRecord(h, name, email.lower(), int(ts), subject, files, renames))
    return records


def is_shallow(repo: str | Path) -> bool:
    """True when the clone was cut short (``--depth``), so older commits are not on this machine."""
    try:
        out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--is-shallow-repository"], capture_output=True, text=True,
                             check=True, encoding="utf-8", errors="replace", timeout=30).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return out.strip() == "true"


def head_sizes(repo: str | Path, rev: str = "HEAD") -> dict[str, int]:
    """Every file at ``rev`` with its size in bytes."""
    try:
        out = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repo), "ls-tree", "-r", "-l", "-z", _check_rev(rev)],
                             capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return {}
    sizes: dict[str, int] = {}
    for entry in out.split("\0"):
        meta, tab, path = entry.partition("\t")
        parts = meta.split()
        if tab and len(parts) == 4 and parts[1] == "blob" and parts[3].isdigit():
            sizes[path] = int(parts[3])
    return sizes


def read_sources(repo: str | Path, rev: str, paths: list[str], max_total: int = 150_000_000) -> dict[str, str]:
    """File contents at ``rev`` in one ``git cat-file --batch`` call. Paths that cannot be named on one line are skipped."""
    names = [p for p in paths if "\n" not in p]
    if not names:
        return {}
    request = "".join(f"{_check_rev(rev)}:{p}\n" for p in names).encode("utf-8", "replace")
    try:
        raw = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"], input=request, capture_output=True, check=True, timeout=300).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return {}
    out: dict[str, str] = {}
    pos, total = 0, 0
    for name in names:
        eol = raw.find(b"\n", pos)
        if eol < 0:
            break
        header = raw[pos:eol].split()
        pos = eol + 1
        if len(header) != 3 or header[1] != b"blob":
            continue                                          # "missing", or not a plain file
        size = int(header[2])
        total += size
        if total <= max_total:
            out[name] = raw[pos:pos + size].decode("utf-8", "replace")
        pos += size + 1
    return out


def head_files(repo: str | Path, rev: str = "HEAD") -> set[str]:
    try:
        out = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repo), "ls-tree", "-r", "-z", "--name-only", _check_rev(rev)],
                             capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout
        return {name for name in out.split("\0") if name}
    except (subprocess.CalledProcessError, FileNotFoundError):
        return set()

