"""Code-aware BM25 index.

Identifiers are split on snake_case / camelCase boundaries so that a query for
"verify webhook signature" matches `verifyWebhookSignature` and
`verify_webhook_signature` alike. No embeddings or network needed, which keeps
indexing fast, deterministic and cheap enough to run on every PR.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .diff import is_test_path, symbol_of

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

STOPWORDS = frozenset(
    ["the", "a", "an", "and", "or", "of", "to", "in", "is", "it", "for", "on", "with", "as", "at", "by", "from", "this", "that", "be", "are", "was", "how", "what", "when", "which", "who", "where", "why", "there", "they", "them", "their", "these", "those", "does", "do", "did", "i", "we", "you", "my", "our", "can", "should", "would", "not", "no", "if", "else", "self", "return", "import", "def", "class", "function", "const", "let", "var", "new", "true", "false", "none", "null"]
)

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".tox", ".mypy_cache"}
INDEXABLE = (
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".java", ".rb", ".rs", ".c", ".cc", ".cpp",
    ".h", ".hpp", ".cs", ".php", ".kt", ".swift", ".sh", ".md", ".rst", ".toml", ".yaml", ".yml", ".json",
)
MAX_FILE_BYTES = 200_000
DOC_SUFFIXES = (".md", ".rst", ".txt")
MANIFESTS = {"package.json", "composer.json", "tsconfig.json", "deno.json", "pyproject.toml", "requirements.txt", "go.mod", "cargo.toml"}
HEAD_LINES = 80


def is_noise(path: str) -> bool:
    """Files that match many queries but explain nothing: lockfiles, minified bundles, data dumps."""
    name = path.rsplit("/", 1)[-1].lower()
    if name in MANIFESTS:
        return False
    if name.endswith((".lock", ".min.js", ".min.css", ".map", ".svg", ".snap")) or "-lock." in name or name.endswith("lock.json"):
        return True
    return name.endswith(".json")          # config and fixture JSON; manifests are allowed above


def is_doc(path: str) -> bool:
    return path.lower().endswith(DOC_SUFFIXES)


def stem(t: str) -> str:
    """Cheap suffix stripping so session/sessions, validate/validated/validation-ish forms agree."""
    for suffix in ("ing", "ed", "es", "s"):
        if t.endswith(suffix) and len(t) - len(suffix) >= 3:
            t = t[: -len(suffix)]
            break
    if t.endswith("e") and len(t) > 3:
        t = t[:-1]
    return t


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for word in _WORD.findall(text):
        for part in _CAMEL.findall(word):
            t = part.lower()
            if len(t) > 1 and t not in STOPWORDS:
                tokens.append(stem(t))
    return tokens


@dataclass
class Chunk:
    path: str
    start: int  # 1-based inclusive
    end: int
    text: str
    title: str = ""          # the function, class or heading this chunk starts with
    doc: bool = False

    @property
    def ref(self) -> str:
        return f"{self.path}:{self.start}-{self.end}"


@dataclass
class Hit:
    chunk: Chunk
    score: float


_HEADING = re.compile(r"^#{1,4}\s+(.+)$")
_TOP_DEF = re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:def|class|function|func|fn)\s+([A-Za-z_]\w*)|^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_]\w+)\s*=\s*(?:async\s*)?(?:\(|function)")


def _boundaries(path: str, lines: list[str]) -> list[tuple[int, str]]:
    """Line indexes where a new logical unit starts, with its name: headings in docs, top-level definitions in code."""
    marks: list[tuple[int, str]] = []
    doc = is_doc(path)
    for i, line in enumerate(lines):
        if doc:
            m = _HEADING.match(line)
            if m:
                marks.append((i, m.group(1).strip()))
        else:
            m = _TOP_DEF.match(line)
            if m:
                marks.append((i, m.group(1) or m.group(2)))
    return marks


def chunk_file(path: str, text: str, size: int = 40, overlap: int = 10) -> list[Chunk]:
    """Split on definitions and headings so a chunk is a whole function or section where possible.

    Units shorter than a few lines are merged with their neighbours, and units longer than
    ``size`` lines fall back to overlapping windows."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines:
        return []
    doc = is_doc(path)
    marks = _boundaries(path, lines)
    starts = [0] + [i for i, _ in marks if i > 0]
    names = {i: n for i, n in marks}
    chunks: list[Chunk] = []

    def emit(a: int, b: int, title: str) -> None:
        body = "\n".join(lines[a:b])
        if body.strip():
            first = next((n for i, n in marks if a <= i < b), "")   # a chunk is named after what it starts with or contains first
            chunks.append(Chunk(path, a + 1, b, body, title or first, doc))

    # Group consecutive units until a group is about `size` lines, never splitting a unit in two groups.
    bounds = starts + [len(lines)]
    i = 0
    while i < len(starts):
        a = bounds[i]
        j = i + 1
        while j < len(starts) and bounds[j + 1] - a <= size:
            j += 1
        b = bounds[j]
        if b - a > size * 1.5:                                 # one long unit: overlapping windows
            step = max(1, size - overlap)
            for s0 in range(a, b, step):
                emit(s0, min(b, s0 + size), names.get(a, "") if s0 == a else "")
                if s0 + size >= b:
                    break
        else:
            emit(a, b, names.get(a, ""))
        i = j
    return chunks


class CodeIndex:
    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.chunks: list[Chunk] = []
        self._tf: list[Counter[str]] = []
        self._df: Counter[str] = Counter()
        self._len: list[int] = []
        self._defs: list[set[str]] = []  # tokens of symbols DEFINED in each chunk
        self._avg = 0.0
        self.heads: dict[str, str] = {}   # first lines of each file, for summaries

    # -- building ---------------------------------------------------------
    def add_file(self, path: str, text: str) -> None:
        if is_noise(path):
            return
        self.heads[path] = "\n".join(text.replace("\r\n", "\n").split("\n")[:HEAD_LINES])
        for chunk in chunk_file(path, text):
            # The path itself is a strong signal ("auth/session.py"); so is the name of what the chunk defines.
            toks = tokenize(chunk.text) + tokenize(path) * 2 + tokenize(chunk.title) * 2
            tf = Counter(toks)
            self.chunks.append(chunk)
            self._tf.append(tf)
            self._len.append(len(toks))
            defined: set[str] = set()
            for line in chunk.text.replace("\r\n", "\n").split("\n"):
                name = symbol_of(line)
                if name:
                    defined.update(tokenize(name))
            self._defs.append(defined)
            for term in tf:
                self._df[term] += 1
        self._avg = sum(self._len) / len(self._len) if self._len else 0.0

    @classmethod
    def from_files(cls, files: dict[str, str]) -> "CodeIndex":
        idx = cls()
        for path, text in files.items():
            idx.add_file(path, text)
        return idx

    @classmethod
    def from_directory(cls, root: str | os.PathLike, max_files: int = 400) -> "CodeIndex":
        return cls.from_files(read_directory(root, max_files))

    # -- querying ---------------------------------------------------------
    def search(self, query: str, k: int = 5, exclude_paths: set[str] | None = None, doc_boost: float = 1.0) -> list[Hit]:
        q_terms = list(dict.fromkeys(tokenize(query)))
        if not q_terms or not self.chunks:
            return []
        n = len(self.chunks)
        scores: list[tuple[float, int]] = []
        wants_tests = any(w in query.lower() for w in ("test", "spec", "fixture"))
        for i, tf in enumerate(self._tf):
            if exclude_paths and self.chunks[i].path in exclude_paths:
                continue
            score = 0.0
            for term in q_terms:
                f = tf.get(term, 0)
                if not f:
                    continue
                df = self._df[term]
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                denom = f + self.k1 * (1 - self.b + self.b * self._len[i] / (self._avg or 1))
                score += idf * f * (self.k1 + 1) / denom
                if term in self._defs[i]:
                    score += idf  # the definition site beats a mere usage site
            if score > 0:
                chunk = self.chunks[i]
                if chunk.doc:
                    score *= doc_boost
                if not wants_tests and is_test_path(chunk.path):
                    score *= 0.7                      # tests mention everything; answers usually live in the code
                scores.append((score, i))
        scores.sort(reverse=True)
        # Keep at most one chunk per file so results are diverse.
        seen: set[str] = set()
        hits: list[Hit] = []
        for score, i in scores:
            chunk = self.chunks[i]
            if chunk.path in seen:
                continue
            seen.add(chunk.path)
            hits.append(Hit(chunk, score))
            if len(hits) >= k:
                break
        return hits

    def find_symbol(self, symbol: str, exclude_paths: set[str] | None = None, limit: int = 5) -> list[tuple[str, int, str]]:
        """Exact word-boundary references to ``symbol``: (path, line, text)."""
        pattern = re.compile(rf"\b{re.escape(symbol)}\b")
        seen: set[tuple[str, int]] = set()
        out: list[tuple[str, int, str]] = []
        for chunk in self.chunks:
            if exclude_paths and chunk.path in exclude_paths:
                continue
            for offset, line in enumerate(chunk.text.replace("\r\n", "\n").split("\n")):
                if pattern.search(line):
                    key = (chunk.path, chunk.start + offset)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append((chunk.path, chunk.start + offset, line.strip()[:120]))
                    if len(out) >= limit:
                        return out
        return out

    def files(self) -> set[str]:
        return {c.path for c in self.chunks}


def read_directory(root: str | os.PathLike, max_files: int = 400) -> dict[str, str]:
    root_path = Path(root)
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            if not name.lower().endswith(INDEXABLE) or is_noise(name):
                continue
            full = Path(dirpath) / name
            try:
                # A checked-out symlink can point anywhere (/etc/passwd, /dev/zero, a FIFO).
                # Only plain files that really live under the root are indexed, read with a bound.
                if full.is_symlink() or not full.is_file() or not full.resolve().is_relative_to(root_path.resolve()):
                    continue
                with open(full, "rb") as fh:
                    raw = fh.read(MAX_FILE_BYTES + 1)
                if len(raw) > MAX_FILE_BYTES:
                    continue
                text = raw.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            out[full.relative_to(root_path).as_posix()] = text
            if len(out) >= max_files:
                return out
    return out
